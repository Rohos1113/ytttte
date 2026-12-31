"""Ordered semantic adapters for scene logic and source-owned dialogue points."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.services.adaptive_batching import adaptive_ordered_batches

#: Код дочернего фона: латиница/цифры/подчёркивания; зона без «__».
_CODE_RE = re.compile(r"^[A-Za-z0-9_]+$")
_MISSING = object()


def _logic_location_code(value: Any) -> str:
    """Корневой код локации сцены: ``локация.код`` из входа или ``код_локации``."""
    if not isinstance(value, Mapping):
        return ""
    location = value.get("локация")
    if isinstance(location, Mapping):
        return str(location.get("код") or "").strip()
    return ""


def scene_records(payload: Any) -> list[dict[str, Any]]:
    """Достать записи сцен из любого вида сохранённой Логики.

    Поддерживает: ответ промта ``{"сцены": [...]}``, голую сцену с
    ``единицы``/``таймлайн``, артефакт ``{"сцены": {"1": payload}}`` и
    батч-обёртку ``{"сцены": {"1": {"сцены": [scene]}}}``. Возвращает копии
    сцен (без мутации входа); ``номер`` подставляется из ключа артефакта.
    """
    def _unwrap(value: Any) -> dict[str, Any] | None:
        if not isinstance(value, Mapping):
            return None
        nested = value.get("сцены")
        if isinstance(nested, list):
            if len(nested) == 1 and isinstance(nested[0], Mapping):
                scene = copy.deepcopy(dict(nested[0]))
                for key in ("натянуто", "нужно", "после_сцены", "в_следующую_сцену"):
                    if key not in scene and key in value:
                        scene[key] = copy.deepcopy(value[key])
                return scene
            return None
        if any(key in value for key in ("единицы", "таймлайн", "код_локации", "дочерние_фоны")):
            return copy.deepcopy(dict(value))
        return None

    records: list[dict[str, Any]] = []
    if isinstance(payload, list):
        for index, row in enumerate(payload, 1):
            scene = _unwrap(row)
            if scene is not None:
                if scene.get("номер") in (None, ""):
                    scene["номер"] = index
                records.append(scene)
        return records
    if not isinstance(payload, Mapping):
        return records
    scenes = payload.get("сцены")
    if isinstance(scenes, list):
        for index, row in enumerate(scenes, 1):
            scene = _unwrap(row)
            if scene is not None:
                if scene.get("номер") in (None, ""):
                    scene["номер"] = index
                records.append(scene)
        return records
    if isinstance(scenes, dict):
        keys = list(scenes)
        if keys and all(str(key).isdecimal() for key in keys):
            keys.sort(key=lambda key: int(key))
        for key in keys:
            scene = _unwrap(scenes[key])
            if scene is not None:
                if scene.get("номер") in (None, ""):
                    scene["номер"] = int(key) if str(key).isdecimal() else key
                records.append(scene)
        return records
    scene = _unwrap(payload)
    if scene is not None:
        if scene.get("номер") in (None, ""):
            scene["номер"] = 1
        records.append(scene)
    return records


def _child_ancestors(
    code: str, parent: str, root: str, by_code: Mapping[str, Mapping[str, Any]]
) -> list[str]:
    """Цепочка предков целевого фона от корня к непосредственному родителю."""
    chain: list[str] = []
    current = parent
    seen: set[str] = set()
    while current and current not in seen:
        seen.add(current)
        chain.append(current)
        if current == root:
            break
        row = by_code.get(current)
        current = str(row.get("родитель") or row.get("parent") or "").strip() if row else ""
    chain.reverse()
    return chain


def _normalize_child_rows(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Нормализованные дочерние фоны одной сцены (без строгих ошибок)."""
    root = str(record.get("код_локации") or "").strip() or _logic_location_code(record)
    raw = record.get("дочерние_фоны")
    if not isinstance(raw, list):
        return []
    by_code: dict[str, Mapping[str, Any]] = {}
    order: list[str] = []
    for row in raw:
        if not isinstance(row, Mapping):
            continue
        code = str(row.get("код") or row.get("code") or "").strip()
        if not code or code in by_code:
            continue
        by_code[code] = row
        order.append(code)
    result: list[dict[str, Any]] = []
    for code in order:
        row = by_code[code]
        parent = str(row.get("родитель") or row.get("parent") or "").strip()
        name = str(row.get("название") or row.get("name") or code).strip()
        visible = str(row.get("что_видно") or row.get("what_visible") or "").strip()
        ancestors = _child_ancestors(code, parent, root, by_code)
        result.append(
            {
                "code": code,
                "name": name,
                "parent": parent,
                "ancestors": ancestors,
                "root": root,
                "what_visible": visible,
                "child": True,
                # Русские алиасы — для кода, который работает с исходным контрактом.
                "код": code,
                "название": name,
                "родитель": parent,
                "что_видно": visible,
            }
        )
    return result


def child_backgrounds_from_payload(
    payload: Any, scene_number: Any = None
) -> list[dict[str, Any]]:
    """Дочерние фоны из Логики/артефакта: код, название, родитель, предки.

    Один источник для ноды «Локации» и прохода до кадров. Одинаковый код в
    разных сценах склеивается в одну запись с общим ``scene_numbers``.
    """
    grouped: dict[str, dict[str, Any]] = {}
    for record in scene_records(payload):
        number = record.get("номер")
        if scene_number is not None and str(number) != str(scene_number):
            continue
        scene_key = int(number) if str(number).isdecimal() else str(number)
        for child in _normalize_child_rows(record):
            existing = grouped.get(child["code"])
            if existing is None:
                child["scene_numbers"] = [scene_key]
                grouped[child["code"]] = child
            elif scene_key not in existing["scene_numbers"]:
                existing["scene_numbers"].append(scene_key)
    return list(grouped.values())


def read_child_backgrounds_from_artifact(path_or_payload: Any) -> list[dict[str, Any]]:
    """Прочитать дочерние фоны из ``scene_logic.json`` (путь или уже JSON)."""
    payload = path_or_payload
    if isinstance(path_or_payload, (str, Path)):
        path = Path(path_or_payload)
        if not path.is_file():
            return []
        payload = json.loads(path.read_text(encoding="utf-8"))
    return child_backgrounds_from_payload(payload)


def _logic_units_after_states(scene: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Конечное состояние персонажей из последних ``после`` единиц сцены."""
    state: dict[str, dict[str, Any]] = {}
    for row in scene.get("начальное_состояние") or []:
        if not isinstance(row, Mapping):
            continue
        code = str(row.get("код") or "").strip()
        if code:
            state[code] = {
                "место": str(row.get("место") or ""),
                "поза": str(row.get("поза") or ""),
                "держит": list(row.get("держит") or []),
            }
    for unit in scene.get("единицы") or []:
        if not isinstance(unit, Mapping):
            continue
        code = str(unit.get("кто_код") or "").strip()
        after = unit.get("после")
        if not code or not isinstance(after, Mapping):
            continue
        state[code] = {
            "место": str(after.get("место") or ""),
            "поза": str(after.get("поза") or ""),
            "держит": list(after.get("держит") or []),
        }
    return [
        {"код": code, **state[code]}
        for code in sorted(state)
        if state[code]["место"] or state[code]["поза"]
    ]


def _check_child_contract(
    record: Mapping[str, Any], root: str, *, scope: str
) -> tuple[list[dict[str, Any]], set[str]]:
    """Проверить ``дочерние_фоны`` сцены; вернуть нормализованные записи и коды."""
    raw = record.get("дочерние_фоны", _MISSING)
    if raw is _MISSING or raw is None:
        return [], set()
    if not isinstance(raw, list):
        raise ValueError(f"{scope}: дочерние_фоны должен быть списком")
    if not root:
        raise ValueError(f"{scope}: нет код_локации — дочерние фоны нельзя привязать к корню")
    errors: list[str] = []
    children: list[dict[str, Any]] = []
    by_code: dict[str, dict[str, Any]] = {}
    for index, row in enumerate(raw, 1):
        if not isinstance(row, Mapping):
            errors.append(f"дочерние_фоны[{index}] — не объект")
            continue
        child = copy.deepcopy(dict(row))
        code = str(child.get("код") or "").strip()
        name = str(child.get("название") or "").strip()
        parent = str(child.get("родитель") or "").strip()
        visible = str(child.get("что_видно") or "").strip()
        if not code:
            errors.append(f"дочерние_фоны[{index}]: пустой код")
            continue
        if not _CODE_RE.fullmatch(code):
            errors.append(f"дочерний фон {code}: код только латиница/цифры/подчёркивания")
        if code in by_code or code == root:
            errors.append(f"дочерний фон {code}: повторный код или совпадает с кодом_локации")
            continue
        if not name:
            errors.append(f"дочерний фон {code}: пустое название")
        if not parent:
            errors.append(f"дочерний фон {code}: пустой родитель")
        if not visible:
            errors.append(f"дочерний фон {code}: пустое что_видно")
        child["код"], child["название"], child["родитель"], child["что_видно"] = (
            code, name, parent, visible
        )
        by_code[code] = child
        children.append(child)
    # Родители и цепочки: только после сбора всех кодов (порядок объявления свободен).
    for child in children:
        code, parent = child["код"], child["родитель"]
        if not parent:
            continue
        if parent != root and parent not in by_code:
            errors.append(f"дочерний фон {code}: родитель {parent} не объявлен и не код_локации")
            continue
        expected_prefix = parent + "__"
        if not code.startswith(expected_prefix):
            errors.append(f"дочерний фон {code}: код должен начинаться с «{expected_prefix}»")
            continue
        zone = code[len(expected_prefix):]
        if not zone or "__" in zone or not _CODE_RE.fullmatch(zone):
            errors.append(f"дочерний фон {code}: зона «{zone}» — одна часть латиницей/цифрами/подчёркиваниями")
        # Цепочка предков обязана закончиться кодом_локации этой сцены.
        seen: set[str] = set()
        current = parent
        valid_chain = False
        while current:
            if current in seen:
                errors.append(f"дочерний фон {code}: цикл в родителях")
                break
            seen.add(current)
            if current == root:
                valid_chain = True
                break
            row = by_code.get(current)
            current = str(row.get("родитель") or "").strip() if row else ""
        if not valid_chain and not any("цикл" in e and code in e for e in errors):
            errors.append(
                f"дочерний фон {code}: цепочка родителей не заканчивается кодом_локации {root}"
            )
    if errors:
        raise ValueError(scope + ": " + "; ".join(errors[:14]))
    return children, set(by_code)


def _normalize_units_scene(
    record: Mapping[str, Any], *, requested: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Проверить и нормализовать сцену нового формата (``единицы``)."""
    scene = copy.deepcopy(dict(record))
    number = scene.get("номер")
    if requested is not None and requested.get("номер") not in (None, ""):
        expected_number = requested.get("номер")
        if number in (None, ""):
            scene["номер"] = expected_number
        elif str(number) != str(expected_number):
            raise ValueError(
                f"Логика сцены: модель вернула номер {number!r}, ожидался {expected_number!r}"
            )
    number = scene.get("номер")
    scope = f"сцена {number if number not in (None, '') else '?'}"
    expected_root = _logic_location_code(requested) if requested is not None else ""
    root = str(scene.get("код_локации") or "").strip()
    if not root:
        if expected_root:
            root = expected_root
        else:
            raise ValueError(f"{scope}: нет код_локации")
        scene["код_локации"] = root
    elif expected_root and root != expected_root:
        raise ValueError(
            f"{scope}: код_локации {root!r} не совпадает с локацией сцены {expected_root!r}"
        )
    children, child_codes = _check_child_contract(scene, root, scope=scope)
    scene["дочерние_фоны"] = children

    units = scene.get("единицы", _MISSING)
    if units is _MISSING:
        raise ValueError(f"{scope}: в новом формате обязательны единицы")
    if not isinstance(units, list):
        raise ValueError(f"{scope}: единицы должен быть списком")
    normalized_units: list[dict[str, Any]] = []
    used: set[str] = set()
    errors: list[str] = []
    for index, row in enumerate(units, 1):
        if not isinstance(row, Mapping):
            errors.append(f"единицы[{index}] — не объект")
            continue
        unit = copy.deepcopy(dict(row))
        raw_code = unit.get("фон_код", _MISSING)
        if raw_code is _MISSING or raw_code is None or raw_code == "":
            code = root  # обратная совместимость: старые единицы без фон_кода
        elif not isinstance(raw_code, str):
            errors.append(f"единицы[{index}]: фон_код должен быть строкой")
            continue
        else:
            code = raw_code.strip()
        if code != root and code not in child_codes:
            errors.append(f"единицы[{index}]: неизвестный фон_код {code!r}")
            continue
        unit["фон_код"] = code
        used.add(code)
        normalized_units.append(unit)
    unused = sorted(child_codes - used)
    if unused:
        errors.append("дочерние фоны объявлены, но не использованы: " + ", ".join(unused))
    if errors:
        raise ValueError(scope + ": " + "; ".join(errors[:14]))
    scene["единицы"] = normalized_units
    return scene


def _is_units_payload(payload: Any) -> bool:
    """Новый формат логики: ``сцены``/``единицы`` (а не старый ``таймлайн``)."""
    if not isinstance(payload, Mapping):
        return False
    if isinstance(payload.get("единицы"), list):
        return True
    scenes = payload.get("сцены")
    if isinstance(scenes, list):
        return bool(scenes) and all(
            isinstance(scene, Mapping) and isinstance(scene.get("единицы"), list)
            for scene in scenes
        )
    return False


def speech_coverage_problem(payload: Any, speech: Any) -> str | None:
    """Проверить, что каждая реплика РЕЧИ адресована отдельной единицей.

    Шоты делят ответ по звеньям Логики и требуют полного набора номеров
    реплик. Если Логика потеряла хотя бы одну реплику (часто короткую вроде
    «Понял.»), Шоты не могут безопасно разбить сцену — ошибка должна
    всплывать здесь, на «Логике», а не на нижней ноде.
    """
    if not isinstance(speech, Mapping):
        return None
    lines = speech.get("реплики") or []
    if not isinstance(lines, list) or not lines:
        return None
    records = scene_records(payload)
    if not records:
        return "Логика сцены: в ответе нет сцены для проверки реплик"
    units = [
        unit for unit in (records[0].get("единицы") or [])
        if isinstance(unit, Mapping)
        and str(unit.get("тип") or "") in {"реплика", "монолог", "речь"}
    ]
    if len(units) != len(lines):
        return (
            f"Логика сцены: реплик в РЕЧИ {len(lines)}, речевых единиц {len(units)}; "
            "каждая реплика, включая короткие, должна быть отдельной единицей "
            "в исходном порядке"
        )
    return None


def normalize_logic_payload(
    payload: Mapping[str, Any], *, scene: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Канонический envelope новой Логики для одной сцены (ровно одна запись)."""
    raw_scenes = payload.get("сцены")
    dropped_note = ""
    if isinstance(raw_scenes, list) and len(raw_scenes) > 1:
        # Модель иногда дробит одну сцену на две записи (например, когда в
        # материале упомянут итог в другой корневой локации). Один вызов —
        # одна сцена: берём запись с номером текущей сцены (или её корнем),
        # а лишние не тащим в результат; это фиксируем в «натянуто».
        records = [row for row in raw_scenes if isinstance(row, Mapping)]
        if len(records) != len(raw_scenes):
            raise ValueError(
                f"Логика сцены: ожидалась одна сцена в сцены, получено {len(raw_scenes)}"
            )
        requested_number = scene.get("номер") if isinstance(scene, Mapping) else None
        expected_root = _logic_location_code(scene) if isinstance(scene, Mapping) else ""
        chosen = None
        if requested_number not in (None, ""):
            chosen = next(
                (row for row in records if str(row.get("номер")) == str(requested_number)),
                None,
            )
        if chosen is None and expected_root:
            chosen = next(
                (
                    row for row in records
                    if str(row.get("код_локации") or "").strip() == expected_root
                ),
                None,
            )
        if chosen is not None:
            dropped = [row for row in records if row is not chosen]
            dropped_nums = [
                str(row.get("номер")) for row in dropped
                if row.get("номер") not in (None, "")
            ]
            dropped_note = (
                f"Модель вернула {len(records)} сцены; для текущей сцены оставлена "
                f"запись №{chosen.get('номер')} ({chosen.get('код_локации')}), "
                "лишние записи отброшены"
                + (f": {', '.join(dropped_nums)}" if dropped_nums else "")
                + "."
            )
            payload = copy.deepcopy(dict(payload))
            payload["сцены"] = [chosen]
            raw_scenes = payload["сцены"]
            from loguru import logger

            logger.warning(
                "Логика сцены: {} (выбрана {}, отброшено {})",
                dropped_note,
                chosen.get("номер"),
                len(dropped),
            )
    if isinstance(raw_scenes, list):
        if len(raw_scenes) != 1 or not isinstance(raw_scenes[0], Mapping):
            raise ValueError(
                f"Логика сцены: ожидалась одна сцена в сцены, получено {len(raw_scenes)}"
            )
        record = raw_scenes[0]
    elif isinstance(raw_scenes, Mapping):
        values = [row for row in raw_scenes.values() if isinstance(row, Mapping)]
        if len(values) != 1:
            raise ValueError(
                f"Логика сцены: ожидалась одна сцена, получено {len(values)}"
            )
        record = values[0]
    elif isinstance(payload.get("единицы"), list):
        record = payload
    else:
        raise ValueError("Логика сцены: новый формат без сцены с единицами")
    normalized = _normalize_units_scene(record, requested=scene)
    envelope = {
        key: copy.deepcopy(value)
        for key, value in payload.items()
        if key != "сцены"
    }
    envelope["сцены"] = [normalized]
    envelope.setdefault("натянуто", None)
    if dropped_note:
        existing = envelope.get("натянуто")
        if isinstance(existing, str) and existing.strip():
            envelope["натянуто"] = existing.rstrip() + " " + dropped_note
        elif existing:
            envelope["натянуто"] = f"{existing}; {dropped_note}"
        else:
            envelope["натянуто"] = dropped_note
    envelope.setdefault("нужно", {})
    after = _logic_units_after_states(normalized)
    if after:
        envelope["после_сцены"] = after
    return envelope


def _checkpoints(project: Any, node_key: str, identity: dict) -> Path:
    digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
    return Path(project.data_dir) / "semantic-adaptive" / node_key / digest


def logic_units(scene: dict, speech: dict) -> list[dict]:
    """Speech already defines chronology; never invent an action/speech ordering."""
    lines = speech.get("реплики") or []
    if lines:
        return [{"реплика": i, "текст": row} for i, row in enumerate(lines, 1)]
    source = str(scene.get("сцена") or scene.get("событие") or "").strip()
    events = [part.strip() for part in re.split(r"\n+|(?<=[.!?])\s+(?=[А-ЯA-Z«])", source) if part.strip()]
    return [{"событие": i, "текст": text} for i, text in enumerate(events or [source], 1)]


def merge_logic(parts: list[dict]) -> dict:
    result = copy.deepcopy(parts[0])
    result["таймлайн"] = []
    result["входы"] = []
    for part in parts:
        result["входы"].extend(copy.deepcopy(part.get("входы") or []))
        result["таймлайн"].extend(copy.deepcopy(part.get("таймлайн") or []))
    for index, row in enumerate(result["таймлайн"], 1):
        row["порядок"] = index
    result["в_следующую_сцену"] = parts[-1].get("в_следующую_сцену", "")
    result["после_сцены"] = parts[-1].get("после_сцены", [])
    objects = []
    for part in parts:
        for item in part.get("предметы") or []:
            if item not in objects:
                objects.append(copy.deepcopy(item))
    result["предметы"] = objects
    return result


async def scene_logic(project: Any, node_key: str, scene: dict, speech: dict, registry: list,
                      master: str, previous: str, following: str,
                      locations_registry: list | None = None,
                      items_registry: list | None = None,
                      existing_children: list | None = None,
                      plan_bits: str = "") -> dict:
    from app.services.plan_cinema import nodes

    prompt = nodes._render(
        master, СЦЕНА=nodes._json(scene), РЕЧЬ=nodes._json(speech),
        БИТЫ=plan_bits or str(scene.get("сцена") or scene.get("событие") or ""),
        ЛОКАЦИЯ=nodes._json(scene.get("локация") or scene.get("паспорт_локации") or {}),
        РЕЕСТР=nodes._json(registry),
        РЕЕСТР_ЛОКАЦИЙ=nodes._json(locations_registry or []),
        РЕЕСТР_ПРЕДМЕТОВ=nodes._json(items_registry or []),
        СУЩЕСТВУЮЩИЕ_ДОЧЕРНИЕ_ФОНЫ=nodes._json(existing_children or []),
        ПРЕДЫДУЩАЯ_СЦЕНА=previous,
        СЛЕДУЮЩАЯ_СЦЕНА=following,
    )
    text = await nodes._ask_text(
        project, node_key, prompt, "Логика сцены: состояния, входы, таймлайн и предметы."
    )
    # Модель иногда добавляет 1–2 лишних символа после закрытия JSON
    # («Extra data»). Берём первый полный объект из ответа, а не требуем,
    # чтобы весь ответ был ровно одним JSON-документом.
    from app.services.ai_result_io import parse_json_object

    try:
        payload = parse_json_object(text)
    except ValueError as exc:
        raise RuntimeError(f"Ответ логики не является полным JSON: {exc}") from exc
    payload = nodes._unwrap_logic(payload)
    if _is_units_payload(payload):
        # Новый контракт: сцена «дочерние_фоны», единица «фон_код». Битый
        # контракт — ошибка (не пропускаем молча); старые артефакты без новых
        # полей сюда не попадают и обрабатываются ниже без изменений.
        normalized = normalize_logic_payload(payload, scene=scene)
        coverage = speech_coverage_problem(normalized, speech)
        if coverage:
            raise ValueError(coverage)
        return normalized
    try:
        payload["после_сцены"] = nodes._logic_after_states(payload)
    except (TypeError, ValueError, AttributeError):
        payload["после_сцены"] = []
    return payload

async def scene_dialogue(project: Any, node_key: str, scene: dict, plan_points: list,
                         owners: dict, characters: dict, master: str) -> tuple[dict, dict]:
    from app.services.plan_cinema import dialogue_semantics, nodes
    from app.services.plan_cinema.dialogue_roster import omit_unregistered_speakers
    from app.services.plan_cinema.dialogue_semantics import validate_dialogue_semantics

    refs = [str(code) for code in scene.get("id_плана") or []]
    selected = [(code, text) for code, text in plan_points if code in refs]
    # Missing references must never expose unrelated plan points as work.
    units = [{"код": code, "текст": text, "владелец": owners.get(code)} for code, text in selected]
    if not units:
        units = [{"код": "scene", "текст": str(scene.get("сцена") or scene.get("событие") or ""),
                  "владелец": scene["номер"]}]
    registry = nodes._registry_list(characters)
    identity = {"version": "dialogue-semantic-v1", "scene": scene, "units": units, "registry": registry,
                "master": master, "critic": Path(dialogue_semantics.__file__).read_text(encoding="utf-8"),
                "model": nodes.node_llm_choice(project, node_key)}

    async def call(part: list[dict], prior: list[dict]) -> dict:
        from loguru import logger

        subscene = copy.deepcopy(scene)
        already = [{"пункт": unit["код"], "сцена": unit["владелец"]} for unit in part
                   if unit["владелец"] is not None and unit["владелец"] != scene["номер"]]
        if already:
            subscene["речь_уже_отыграна"] = already
        if len(part) != len(units):
            subscene["id_плана"] = [unit["код"] for unit in part]
            subscene["контекст_полной_сцены"] = {key: scene.get(key) for key in ("сцена", "событие")}
            subscene["сцена"] = subscene["событие"] = "\n".join(unit["текст"] for unit in part)
        plan = "\n".join(unit["код"] + ": " + unit["текст"] for unit in part)
        if already:
            plan += "\nРечь этих пунктов уже отыграна в другой сцене; здесь не повторять: " + nodes._json(already)
        accepted = [row for speech in prior for row in speech.get("реплики") or []]
        scope = ("Речь только назначенных пунктов текущей сцены. Соблюдай владельцев речи. "
                 "Полная сцена — контекст, другие пункты не исполняй. Не повторяй принятую речь: "
                 + nodes._json(accepted))
        prompt = nodes._render(master, СЦЕНА=nodes._json(subscene), ПЛАН=plan, РЕЕСТР=nodes._json(registry))

        # Смысловая приёмка не должна валить ноду: отклонённую пачку
        # перегенерируем с замечаниями критика. Для многоточечной пачки после
        # исчерпания попыток отдаём ошибку adaptive batching, чтобы он разбил
        # её на более мелкие; одиночная сцена после попыток получает «нет».
        attempts = 4
        last_issues: list[str] = []
        last_speech: dict[str, Any] | None = None
        for attempt in range(1, attempts + 1):
            attempt_scope = scope
            if last_issues:
                attempt_scope += (
                    "\nПРЕДЫДУЩИЙ ОТВЕТ ОТКЛОНЁН. Перегенерируй JSON заново и исправь замечания. "
                    "Не добавляй новых участников, приказов и действий, не подтверждённых сценой/планом; "
                    "исправь грамматику и пунктуацию. Замечания: " + nodes._json(last_issues[:8])
                )
                if last_speech is not None:
                    attempt_scope += "\nПредыдущий ответ: " + nodes._json(last_speech)
            raw = await nodes._ask_json(project, node_key, prompt, attempt_scope)
            speech, _omitted = omit_unregistered_speakers(nodes._normalize_speech_payload(raw), set(characters))
            participants = list(scene.get("персонажи") or [])
            for row in speech.get("реплики") or []:
                if row.get("кто") in characters and row["кто"] not in participants:
                    participants.append(row["кто"])
            issues = list(nodes._gates().dialog_problems(speech, participants, sorted(characters), plan_text="", max_replicas=None))
            if not issues:
                async def review(text: str) -> dict:
                    return await nodes._ask_json(project, node_key, text, "Независимая смысловая приёмка текущих пунктов.")
                issues = await validate_dialogue_semantics(subscene, speech, registry, plan, review)
            if not issues:
                return speech
            last_issues = list(issues)
            last_speech = speech
            logger.warning(
                "[#{}] {}: сцена {}, пачка {}, попытка {}/{} отклонена: {}",
                getattr(project, "id", "?"), node_key, scene.get("номер"), len(part),
                attempt, attempts, "; ".join(last_issues[:4]),
            )
        if len(part) > 1:
            raise ValueError("Пачка диалогов не принята: " + "; ".join(last_issues[:8]))
        logger.warning(
            "[#{}] {}: сцена {} после {} попыток оставлена без речи — {}",
            getattr(project, "id", "?"), node_key, scene.get("номер"), attempts,
            "; ".join(last_issues[:4]),
        )
        return {"тип": "нет", "реплики": []}

    parts = await adaptive_ordered_batches(units, call=call, checkpoint_dir=_checkpoints(project, node_key, identity),
                                           identity=identity, max_depth=max(8, len(units).bit_length()))
    replies = [copy.deepcopy(row) for part in parts for row in part.get("реплики") or []]

    def _merge_single_speaker(rows: list[dict]) -> list[dict]:
        if not rows:
            return rows
        speakers = {str(row.get("кто") or "") for row in rows}
        if len(speakers) != 1:
            return rows
        first = rows[0]
        texts = [str(row.get("текст") or "").strip() for row in rows]
        first["текст"] = " ".join(text for text in texts if text)
        if not first.get("эмоция"):
            for row in rows[1:]:
                if row.get("эмоция"):
                    first["эмоция"] = row["эмоция"]
                    break
        return [first]

    # «Монолог» по контракту — ровно одна реплика; несколько реплик одного
    # говорящего склеиваем в одну. «Диалог» — 2–6 реплик и минимум два «кто».
    replies = _merge_single_speaker(replies)
    if len(replies) > 6:
        replies = _merge_single_speaker(replies[:6])
    for index, row in enumerate(replies, 1):
        if "номер" in row:
            row["номер"] = index
        if "id" in row:
            row["id"] = index
    speakers = {str(row.get("кто") or "") for row in replies}
    kind = "нет" if not replies else "монолог" if len(speakers) <= 1 else "диалог"
    speech = {"тип": kind, "реплики": replies}
    participants = list(scene.get("персонажи") or [])
    for row in replies:
        if row.get("кто") in characters and row["кто"] not in participants:
            participants.append(row["кто"])
    scene["персонажи"] = participants
    issues = nodes._gates().dialog_problems(speech, participants, sorted(characters), plan_text="", max_replicas=None)
    if issues:
        raise ValueError("Склейка диалогов не принята: " + "; ".join(issues[:8]))
    return scene, speech
