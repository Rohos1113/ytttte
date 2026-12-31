"""Подробные покадровые пространственные описания по звеньям логики.

Нода «Пространство» стоит перед «Шотами» и ничего в них не меняет. Кадр здесь —
одно звено логики: его ``до`` и ``после``. Состояние сцены берётся только из
этой логики (начальное состояние и ``до``/``после`` звеньев), без предыдущей
сцены и без переноса между сценами.

Пространственный агент не меняет факты логики: состав персонажей/предметов,
владение и ``держит`` остаются ровно теми, что в звене. Он добавляет только
подробную геометрию и позу. Поэтому ответ модели не переписывает факты, а
сливается с проверенным каркасом кадра.
"""
from __future__ import annotations

import copy
import difflib
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

SPACE_ATTR = "пространственные_кадры"
ARTIFACT_SPACE = "space_frames.json"
#: Максимум звеньев-кадров в одном вызове модели. При обрыве длинного ответа
#: adaptive_batching сам делит пачку пополам и сохраняет принятые части.
MAX_BATCH_FRAMES = 4

#: Поля, которые модель обязана заполнить для персонажа.
_CHARACTER_DETAIL_FIELDS = ("где", "поза", "корпус", "взгляд", "руки")
#: Поля, которые модель обязана заполнить для предмета.
_ITEM_DETAIL_FIELDS = ("где", "состояние")


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _norm(value: Any) -> str:
    return " ".join(_text(value).casefold().split())


def _code(value: Any) -> str:
    return _text(value)


def _character_cards(characters: Any) -> dict[str, dict[str, Any]]:
    """Реестр ``c01…`` в словаре не зависит от того, dict это или список."""
    rows: Any
    if isinstance(characters, Mapping):
        rows = characters.values()
    elif isinstance(characters, Sequence) and not isinstance(characters, (str, bytes)):
        rows = characters
    else:
        rows = []
    cards: dict[str, dict[str, Any]] = {}
    for raw in rows:
        if not isinstance(raw, Mapping):
            continue
        code = _code(raw.get("id") or raw.get("код"))
        if code:
            cards[code] = dict(raw)
    return cards


def _characters_by_name(cards: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for code, card in cards.items():
        name = _text(card.get("имя") or card.get("name"))
        if not name:
            continue
        variants = {_norm(name)}
        first = _norm(name.split(",", 1)[0])
        if first:
            variants.add(first)
        for alias in variants:
            aliases.setdefault(alias, code)
    return aliases


def character_code_for_name(name: Any, characters: Any) -> str | None:
    cards = _character_cards(characters)
    aliases = _characters_by_name(cards)
    value = _norm(name)
    if not value:
        return None
    if value in aliases:
        return aliases[value]
    if value in cards:
        return value
    return None


def _item_entries(items: Any) -> list[dict[str, str]]:
    if isinstance(items, Mapping):
        raw_items: Any = items.values()
    elif isinstance(items, Sequence) and not isinstance(items, (str, bytes)):
        raw_items = items
    else:
        raw_items = []
    entries: list[dict[str, str]] = []
    for raw in raw_items:
        if not isinstance(raw, Mapping):
            continue
        code = _code(raw.get("код") or raw.get("code"))
        name = _text(raw.get("название") or raw.get("name") or raw.get("id"))
        if code and name:
            entries.append({"код": code, "название": name})
    return entries


_ITEM_ALIAS_SEPARATORS = frozenset(" —–-,;:([{/|\t")


def _item_names_match(left: Any, right: Any) -> bool:
    """Одно название — короткий алиас другого («клинок» и «клинок — тёмный…»).

    Сравнение только по границе слова: «болтер» и «болтеры» — разные предметы,
    а «клинок» и «клинок — тёмный, с болезненным узором» — один.
    """
    a = _norm(left)
    b = _norm(right)
    if not a or not b:
        return False
    if a == b:
        return True
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    if not long.startswith(short):
        return False
    return len(long) == len(short) or long[len(short)] in _ITEM_ALIAS_SEPARATORS


def _item_code_for_name(name: Any, items: Any) -> str:
    target = _norm(name)
    if not target:
        return ""
    entries = _item_entries(items)
    for entry in entries:
        if _norm(entry["код"]) == target:
            return entry["код"]
    for entry in entries:
        if _item_names_match(entry["название"], name):
            return entry["код"]
    # Любой код из реестра, даже если название написано иначе.
    for entry in entries:
        if _item_names_match(entry["код"], name):
            return entry["код"]
    return ""


def item_code_for_name(name: Any, items: Any) -> str:
    return _item_code_for_name(name, items)


def _base_character_name(name: Any) -> str:
    value = _text(name)
    for marker in (" — ", " - ", " (вариация"):
        if marker in value:
            value = value.split(marker, 1)[0]
    return value.strip()


def _worn_in_text(item_name: Any, text: Any) -> bool:
    """Надето ли изделие: «в рубище», «облачён в рубище» и т. п.

    В исходнике встречаются разные написания одного изделия («рубише» и
    «рубище»), поэтому допускаем близкое написание отдельного слова.
    """
    target = _norm(item_name)
    body = _norm(text)
    if not target or not body:
        return False
    direct = (
        rf"\bв\s+{re.escape(target)}\b",
        rf"\bна\s+{re.escape(target)}\b",
    )
    if any(re.search(pattern, body) for pattern in direct):
        return True
    for match in re.finditer(r"\b(?:в|на)\s+([а-яёa-z0-9-]+)", body):
        token = match.group(1)
        if difflib.SequenceMatcher(None, target, token).ratio() >= 0.8:
            return True
    return False


def _logic_item_pairs(logic: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Все пары (название, код) предметов, которые встречаются в логике."""
    pairs: list[tuple[str, str]] = []

    def add(name: Any, code: Any = "") -> None:
        value = _text(name)
        if value:
            pairs.append((value, _code(code)))

    def scan_item_block(item: Any) -> None:
        if not isinstance(item, Mapping):
            add(item)
            return
        add(item.get("название") or item.get("name") or item.get("id"), item.get("код") or item.get("code"))

    def scan_state(state: Any) -> None:
        if not isinstance(state, Mapping):
            return
        held = state.get("держит") or state.get("держит_после") or []
        if isinstance(held, Sequence) and not isinstance(held, (str, bytes)):
            for item in held:
                add(item)
        # Старый формат звена-предмета: {"где": ..., "у_кого": ...}.
        if "где" in state and ("состояние" in state or "у_кого" in state):
            add(state.get("название") or state.get("кто"))

    def scan_link(link: Mapping[str, Any]) -> None:
        actor = _code(link.get("кто_код") or link.get("код"))
        if actor and actor.startswith("p") and link.get("кто"):
            add(link.get("кто"), actor)
        scan_state(link.get("до"))
        scan_state(link.get("после"))
        held = link.get("держит_после")
        if isinstance(held, Sequence) and not isinstance(held, (str, bytes)):
            for item in held:
                add(item)

    for block in (logic.get("предметы") or []):
        scan_item_block(block)
    need = logic.get("нужно")
    if isinstance(need, Mapping):
        for block in need.get("предметы") or []:
            scan_item_block(block)
    for scene in logic.get("сцены") or []:
        if not isinstance(scene, Mapping):
            continue
        for char in scene.get("начальное_состояние") or []:
            scan_state(char)
        scene_need = scene.get("нужно")
        if isinstance(scene_need, Mapping):
            for block in scene_need.get("предметы") or []:
                scan_item_block(block)
        for link in scene.get("единицы") or []:
            if isinstance(link, Mapping):
                scan_link(link)
    for char in logic.get("начальное_состояние") or []:
        scan_state(char)
    for link in logic.get("таймлайн") or []:
        if isinstance(link, Mapping):
            scan_link(link)
    return pairs


def build_item_registry(
    project_items: Sequence[Any] | None,
    scenes: Sequence[Mapping[str, Any]],
    logics: Sequence[Mapping[str, Any]],
) -> list[dict[str, str]]:
    """Единый реестр предметов сцены/проекта с устойчивыми кодами ``pNN``.

    Сначала используются коды, уже назначенные логикой. Короткие алиасы
    («клинок» для «клинок — тёмный…») привязываются к уже существующему коду:
    один предмет не должен получать второй ``pNN``. Новым именам коды выдаются
    по порядку появления. Проектные описания и перечни предметов сцен идут
    первыми, поэтому повторный прогон на тех же данных даёт те же коды.
    """
    entries: list[dict[str, str]] = []
    by_name: dict[str, int] = {}
    by_code: dict[str, int] = {}
    used: set[str] = set()

    def add(name: Any, wanted: Any = "") -> None:
        value = _text(name)
        if not value:
            return
        key = _norm(value)
        code = _code(wanted)
        if key in by_name:
            entry = entries[by_name[key]]
            if code and code not in used and not entry["код"]:
                entry["код"] = code
                used.add(code)
                by_code[code] = by_name[key]
            return
        # Тот же код, короткое/длинное написание: это один предмет.
        if code and code in by_code:
            entry = entries[by_code[code]]
            if _item_names_match(entry["название"], value):
                if len(key) < len(_norm(entry["название"])):
                    entry["название"] = value
                by_name[key] = by_code[code]
                return
        # Код мог ещё не прийти, но название уже совпало с существующей записью.
        for index, entry in enumerate(entries):
            if not _item_names_match(entry["название"], value):
                continue
            by_name[key] = index
            if len(key) < len(_norm(entry["название"])):
                entry["название"] = value
            if code and code not in used and entry["код"] != code:
                # Не перекодируем уже существующий предмет: логика должна
                # использовать его код. Новый код здесь только для пустой
                # записи (например, проектное описание без кода).
                if not entry["код"]:
                    entry["код"] = code
                    used.add(code)
                    by_code[code] = index
            return
        if not code or code in used:
            number = 1
            while f"p{number:02d}" in used:
                number += 1
            code = f"p{number:02d}"
        used.add(code)
        by_code[code] = len(entries)
        by_name[key] = len(entries)
        entries.append({"код": code, "название": value})

    for raw in project_items or []:
        if isinstance(raw, Mapping):
            add(raw.get("название") or raw.get("name") or raw.get("id"), raw.get("код"))
        else:
            add(raw)
    for scene in scenes:
        if not isinstance(scene, Mapping):
            continue
        for raw in scene.get("предметы") or []:
            if isinstance(raw, Mapping):
                add(raw.get("название") or raw.get("name") or raw.get("id"), raw.get("код"))
            else:
                add(raw)
    for logic in logics:
        if isinstance(logic, Mapping):
            for name, code in _logic_item_pairs(logic):
                add(name, code)
    return entries


def item_names_for_scene(scene_items: Sequence[Any], logic: Mapping[str, Any]) -> set[str]:
    names = {_norm(item) for item in scene_items if _text(item)}
    for name, _code in _logic_item_pairs(logic):
        names.add(_norm(name))
    return {name for name in names if name}


def items_for_scene(
    scene_items: Sequence[Any], logic: Mapping[str, Any], registry: Sequence[Mapping[str, Any]]
) -> list[dict[str, str]]:
    names = item_names_for_scene(scene_items, logic)
    result: list[dict[str, str]] = []
    for item in registry:
        if not isinstance(item, Mapping):
            continue
        code = _text(item.get("код"))
        item_name = _text(item.get("название"))
        matched = _norm(item_name) in names or _norm(code) in names
        if not matched:
            matched = any(_item_names_match(item_name, name) for name in names)
        if matched:
            result.append({"код": code, "название": item_name})
    return result


def _item_lookup(items: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    lookup: dict[str, str] = {}
    for item in items:
        if not isinstance(item, Mapping):
            continue
        code = _text(item.get("код"))
        name = _text(item.get("название"))
        if code:
            lookup[_norm(name)] = code
            lookup[_norm(code)] = code
    return lookup


def _character_key(code: Any, name: Any) -> str:
    value = _code(code)
    if value:
        return value
    return "имя:" + _norm(name)


def _held_codes(raw: Mapping[str, Any], items: Sequence[Mapping[str, Any]]) -> list[str]:
    lookup = _item_lookup(items)
    held: list[str] = []
    for value in raw.get("держит") or []:
        raw_value = _code(value)
        item_code = lookup.get(_norm(value), "")
        if not item_code and raw_value.startswith("p"):
            item_code = raw_value
        if not item_code:
            item_code = _item_code_for_name(value, items)
        if item_code and item_code not in held:
            held.append(item_code)
    return held


def _character_state(
    raw: Mapping[str, Any], cards: Mapping[str, Mapping[str, Any]], items: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    code = _code(raw.get("код") or raw.get("id"))
    card = cards.get(code, {})
    name = _text(raw.get("имя") or raw.get("name") or card.get("имя") or card.get("name"))
    return {
        "код": code,
        "имя": name,
        "где": _text(raw.get("место") or raw.get("где")),
        "поза": _text(raw.get("поза")),
        "взгляд": _text(raw.get("взгляд")),
        "держит": _held_codes(raw, items),
        "виден": bool(raw.get("виден", True)),
        "занятие": _text(raw.get("занятие")),
    }


def _updated_character(
    base: Mapping[str, Any], raw: Mapping[str, Any],
    cards: Mapping[str, Mapping[str, Any]], items: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Обновить уже нормализованное состояние полями звена (без потери ``держит``)."""
    state = dict(base)
    code = _code(raw.get("код") or raw.get("id")) or _code(state.get("код"))
    card = cards.get(code, {})
    if raw.get("имя") or raw.get("name"):
        state["имя"] = _text(raw.get("имя") or raw.get("name"))
    elif not state.get("имя"):
        state["имя"] = _text(card.get("имя") or card.get("name"))
    if code:
        state["код"] = code
    if "место" in raw or "где" in raw:
        state["где"] = _text(raw.get("место") or raw.get("где"))
    if "поза" in raw:
        state["поза"] = _text(raw.get("поза"))
    if "взгляд" in raw:
        state["взгляд"] = _text(raw.get("взгляд"))
    if "держит" in raw:
        state["держит"] = _held_codes(raw, items)
    if "виден" in raw:
        state["виден"] = bool(raw.get("виден"))
    if "занятие" in raw:
        state["занятие"] = _text(raw.get("занятие"))
    return state


def _item_owner_from_logic(raw: Any, characters: Any) -> tuple[str | None, str]:
    """Вернуть (код персонажа-владельца, куда положить текстовое «у_кого»).

    В логике владелец часто записан фразой: «Лоргар; открыто на экране»,
    «Ангрон, внутри своей капсулы», «Несущие Слово внутри десантных капсул».
    Отделяем имя/код персонажа от остатка, чтобы не терять и владельца, и
    начальное место предмета.
    """
    text = _text(raw)
    if not text:
        return None, ""
    cards = _character_cards(characters)
    if text in cards:
        return text, ""
    found = character_code_for_name(text, characters)
    if found:
        return found, ""

    # Фраза с разделителем: «Лоргар; открыто…», «Ангрон, внутри…».
    parts = re.split(r"\s*[;]\s*|\s*,\s*", text, maxsplit=1)
    if len(parts) == 2:
        head, tail = parts[0].strip(), parts[1].strip()
        head = re.sub(r"^(?:у|при)\s+", "", head, flags=re.I)
        owner = character_code_for_name(head, characters)
        if owner:
            return owner, tail

    # Имя в начале фразы: «Несущие Слово внутри…».
    candidates: list[tuple[str, str]] = []
    for code, card in cards.items():
        name = _text(card.get("имя") or card.get("name"))
        if name:
            candidates.append((name, code))
    for name, code in sorted(candidates, key=lambda item: len(item[0]), reverse=True):
        if not _norm(text).startswith(_norm(name)):
            continue
        rest = text[len(name):].strip(" ,;:-—")
        if rest and text[len(name):len(name) + 1] not in (" ", ",", ";", ":", "-", "—"):
            continue
        return code, rest
    return None, text


def _initial_item_states(
    logic: Mapping[str, Any],
    items: Sequence[Mapping[str, Any]],
    characters: Any,
) -> dict[str, dict[str, Any]]:
    by_name: dict[str, str] = {}
    for item in items:
        code = _text(item.get("код"))
        if code:
            by_name[_norm(item.get("название"))] = code
    states: dict[str, dict[str, Any]] = {}
    for entry in items:
        code = _text(entry.get("код"))
        if not code:
            continue
        states[code] = {
            "код": code,
            "название": _text(entry.get("название")),
            "где": "",
            "у_кого": None,
            "состояние": "",
            "виден": True,
        }

    blocks: list[Mapping[str, Any]] = []
    for block in logic.get("предметы") or []:
        if isinstance(block, Mapping):
            blocks.append(block)
    need = logic.get("нужно")
    if isinstance(need, Mapping):
        blocks.extend(block for block in need.get("предметы") or [] if isinstance(block, Mapping))
    for scene in logic.get("сцены") or []:
        if not isinstance(scene, Mapping):
            continue
        scene_need = scene.get("нужно")
        if isinstance(scene_need, Mapping):
            blocks.extend(block for block in scene_need.get("предметы") or [] if isinstance(block, Mapping))

    for block in blocks:
        name = _text(block.get("название") or block.get("name") or block.get("id"))
        code = _text(block.get("код")) or by_name.get(_norm(name), "")
        if not code:
            code = _item_code_for_name(name, items)
        if not code:
            continue
        state = states.setdefault(
            code,
            {"код": code, "название": name, "где": "", "у_кого": None, "состояние": "", "виден": True},
        )
        if not state["название"]:
            state["название"] = name
        owner_raw = block.get("у_кого_в_начале", block.get("у_кого"))
        owner_code, owner_text = _item_owner_from_logic(owner_raw, characters)
        if owner_code:
            state["у_кого"] = owner_code
        if owner_text:
            state["где"] = owner_text
        where = _text(block.get("где"))
        if where:
            state["где"] = where
        # «что_с_ним_делают» — это сценарий на всю сцену, а не начальное
        # состояние. В стартовый кадр попадает только явное состояние.
        state["состояние"] = _text(block.get("состояние") or block.get("что_происходит"))
        if "виден" in block:
            state["виден"] = bool(block.get("виден"))
    return states


def _normalize_side(
    char_states: Mapping[str, Mapping[str, Any]],
    item_states: Mapping[str, Mapping[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    characters = [copy.deepcopy(dict(value)) for _, value in sorted(char_states.items())]
    items = [copy.deepcopy(dict(value)) for _, value in sorted(item_states.items())]
    return {"персонажи": characters, "предметы": items}


def _sync_ownership(
    char_states: dict[str, dict[str, Any]],
    item_states: dict[str, dict[str, Any]],
    preferred_holder: str | None = None,
) -> None:
    """Синхронизировать ``держит`` и ``у_кого`` у предметов в руках.

    ``у_кого`` — это не только «в руках»: экран может быть «у Лоргара», а
    капсулы — «у Несущих Слово». Поэтому предмет, который никто не держит,
    не теряет владельца-ассоциацию. Освобождение из рук обрабатывает
    ``_release_items`` отдельно.
    """
    holders: dict[str, list[str]] = {}
    for key, char in char_states.items():
        for code in char.get("держит") or []:
            holders.setdefault(code, []).append(key)
    for code, keys in holders.items():
        unique: list[str] = []
        for key in keys:
            if key not in unique:
                unique.append(key)
        if len(unique) > 1:
            if preferred_holder in unique:
                keep = preferred_holder
            else:
                keep = sorted(unique)[-1]
            for key in unique:
                if key != keep:
                    char_states[key]["держит"] = [
                        item for item in char_states[key]["держит"] if item != code
                    ]
            unique = [keep]
        item = item_states.get(code)
        if item is None:
            continue
        holder = char_states[unique[0]]
        owner = _code(holder.get("код"))
        item["у_кого"] = owner or None
        item["где"] = f"в руках {_text(holder.get('имя')) or unique[0]}"
        item["виден"] = True


def _set_item_owner(
    item_states: dict[str, dict[str, Any]],
    char_states: dict[str, dict[str, Any]],
    item_code: str,
    owner_code: str | None,
) -> None:
    """Сменить владельца предмета, не дорисовывая его в ``держит``.

    Владение и удержание — разные факты. Например, послание на экране может
    быть «у Лоргара», но не в его руках; капсулы — «у Несущих Слово», но не
    в ладонях. Руки задаются только полем ``держит`` персонажа. Если предмет
    явно выпущен/положен (``у_кого: null``), убираем его из чужих рук.
    """
    for char in char_states.values():
        held = list(char.get("держит") or [])
        if owner_code and _code(char.get("код")) == owner_code:
            continue
        if item_code in held:
            held.remove(item_code)
            char["держит"] = held
    item = item_states.get(item_code)
    if item is not None:
        item["у_кого"] = owner_code or None


def _neutral_activity(where: Any) -> str:
    value = _norm(where)
    if "тоннел" in value:
        return "идёт по тоннелю"
    if "рядах" in value or "строю" in value:
        return "стоит в смешанных рядах"
    if "коридор" in value:
        return "находится в коридоре"
    if "терминал" in value:
        return "находится у терминала"
    if "стол" in value:
        return "стоит у стола"
    if "лож" in value:
        return "стоит вокруг ложа"
    if "капсул" in value:
        return "находится в капсуле"
    return "присутствует"


def _release_items(
    previous_chars: Mapping[str, Mapping[str, Any]],
    current_chars: dict[str, dict[str, Any]],
    current_items: dict[str, dict[str, Any]],
    *,
    actor_code: str = "",
) -> None:
    """Снять владельца с предмета, который выпал/выпущен из рук."""
    for key, char in current_chars.items():
        previous = previous_chars.get(key) or {}
        before = set(previous.get("держит") or [])
        after = set(char.get("держит") or [])
        for code in before - after:
            if any(code in (other.get("держит") or []) for other in current_chars.values()):
                continue
            item = current_items.get(code)
            if item is None:
                continue
            item["у_кого"] = None
            if _text(item.get("где")).startswith("в руках "):
                item["где"] = ""
            # Если предмет забрали у не-актёра, его занятие «с клинком»
            # перестаёт быть правдой. Актора не трогаем: у него сейчас
            # действие с этим предметом.
            if _code(char.get("код")) != actor_code:
                activity = _text(char.get("занятие"))
                name = _text(item.get("название"))
                if name and (
                    _norm(name) in _norm(activity)
                    or name.split()[0].casefold() in _norm(activity)
                ):
                    char["занятие"] = _neutral_activity(char.get("где"))


def _wear_items_for_actor(
    actor_code: str,
    actor: Mapping[str, Any] | None,
    char_states: Mapping[str, Mapping[str, Any]],
    item_states: dict[str, dict[str, Any]],
) -> None:
    """Если персонаж «в рубище», изделие больше не висит на крюке."""
    if not actor or not actor_code:
        return
    text = " ".join([_text(actor.get("поза")), _text(actor.get("руки"))])
    if not text:
        return
    held = {code for char in char_states.values() for code in (char.get("держит") or [])}
    for code, item in item_states.items():
        if code in held or item.get("у_кого") == actor_code:
            continue
        if not _worn_in_text(item.get("название"), text):
            continue
        item["у_кого"] = actor_code
        item["где"] = f"на персонаже: {_base_character_name(actor.get('имя') or actor_code)}"
        if not _text(item.get("состояние")):
            item["состояние"] = "надето"


def _repair_stale_contacts(char_states: dict[str, dict[str, Any]]) -> None:
    """Разорвать контакт с персонажем, который уже ушёл/лёг.

    Логика иногда переносит только действия ведущего персонажа, а руки
    партнёра остаются на прежнем месте. Пространство обязано не описывать
    руку на плече человека, который уже в другом помещении, и не держать
    тело над ложем, в котором оно уже лежит.
    """
    for key, char in char_states.items():
        where = _norm(char.get("где"))
        pose = _text(char.get("поза"))
        hands = _text(char.get("руки"))
        body = _norm(pose + " " + hands)
        target_in_tunnel = any(
            other_key != key and "тоннел" in _norm(other.get("где"))
            for other_key, other in char_states.items()
        )
        if "тоннел" not in where and target_in_tunnel and "на плече" in body:
            char["поза"] = "Стоит на ногах у центрального стола в тени."
            char["руки"] = (
                "Правая рука опущена вдоль тела; левая рука опущена вдоль тела. "
                "Предметов в руках нет."
            )
            char["взгляд"] = "Голова и взгляд направлены к входу в технический тоннель."
            char["корпус"] = "Обращён к входу в технический тоннель."
            char["занятие"] = "стоит в тени"
            continue
        target_in_bed = any(
            other_key != key
            and re.search(r"\bв\s+[^.;,]*ложе\b", _norm(other.get("где")))
            for other_key, other in char_states.items()
        )
        if target_in_bed and "поддерживают" in body and "над ложем" in body:
            char["поза"] = "Стоят вокруг ложа, корпуса обращены к центру; головы склонены к Хорусу."
            char["руки"] = "Руки опущены вдоль тела."
            char["занятие"] = "стоят вокруг ложа"


def _action_activity(action: Any, limit: int = 100) -> str:
    value = _text(action).split(";", 1)[0].strip().rstrip(".")
    if not value:
        return ""
    if value[0].isupper():
        value = value[0].lower() + value[1:]
    if len(value) > limit:
        value = value[:limit].rsplit(" ", 1)[0].rstrip(",;:—") + "…"
    return value


def _repair_occupations(
    char_states: dict[str, dict[str, Any]],
    item_states: Mapping[str, Mapping[str, Any]],
    *,
    action: Any,
    actor_code: str,
) -> None:
    """Убрать ``занятие``, которое уже не соответствует месту/рукам.

    Логика задаёт занятие только на входе сцены. Дальше персонаж может уйти в
    тоннель, выйти из капсулы, взять/отдать клинок или начать печатать — а
    старое «изучает карты», «стоит с клинком», «готовится выйти» остаётся.
    Здесь чиним именно такие противоречия, не переписывая корректные занятия.
    """
    action_text = _action_activity(action)
    action_norm = _norm(action)
    for _key, char in char_states.items():
        activity = _text(char.get("занятие"))
        if not activity:
            continue
        code = _code(char.get("код"))
        is_actor = bool(actor_code and code == actor_code and not actor_code.startswith("p"))
        where = _norm(char.get("где"))
        hands = _norm(char.get("руки"))
        holds = char.get("держит") or []
        held_names = [
            _text((item_states.get(held) or {}).get("название"))
            for held in holds
        ]

        # 1. «стоит с клинком», хотя клинок уже у другого.
        if "с клинком" in _norm(activity) and not any(
            "клинок" in _norm(name) for name in held_names
        ):
            activity = re.sub(r"\s*с\s+клинк\w*", "", activity, flags=re.I).strip(" ,;")
            if not activity:
                activity = "стоит"

        # 2. «изучает карты», хотя персонаж уже в тоннеле или взял клинок.
        if "изучает карты" in _norm(activity) and ("тоннел" in where or holds):
            if is_actor and action_text:
                activity = action_text
            elif "тоннел" in where:
                activity = "идёт по тоннелю"
            elif held_names:
                activity = f"держит {held_names[0]}"

        # 3. «готовятся выйти из капсул», хотя они уже в рядах/коридоре.
        if "выйти из капсул" in _norm(activity) and "десантных капсул" not in where:
            if "коридор" in where:
                activity = "выступает в коридоре" if is_actor else "находится в коридоре"
            elif "рядах" in where or "строю" in where:
                activity = "стоит в смешанных рядах"
            else:
                activity = "находится в расположении"
        if "коридор" in where and "стоит в смешанных рядах" in _norm(activity):
            activity = "выступает в коридоре" if is_actor else "находится в коридоре"
        if "коридор" in where and "выступает в коридоре" in _norm(activity) and not is_actor:
            activity = "находится в коридоре"

        # 3b. Актёр уже в тоннеле, а занятие осталось от стола.
        if is_actor and "тоннел" in where and "тоннел" not in _norm(activity):
            activity = action_text or "идёт по тоннелю"

        # 4. Терминал: «готовится набрать» после начала набора/передачи/ответа.
        if any(
            marker in _norm(activity)
            for marker in (
                "готовится набрать",
                "набирает сообщение",
                "передаёт сообщение",
                "передает сообщение",
                "слушает ответ",
                "отключает вокс",
            )
        ):
            if is_actor:
                if "набирает" in action_norm:
                    activity = "набирает сообщение"
                elif "передаёт" in action_norm or "передает" in action_norm:
                    activity = "передаёт сообщение"
                elif "отключает" in action_norm:
                    activity = "отключает вокс-связь"
                elif "звучит ответ" in action_norm:
                    activity = "слушает ответ"
                elif "стоит" in action_norm:
                    activity = "стоит у терминала"
            elif "звучит" in action_norm and "ответ" in action_norm:
                activity = "слушает ответ"
            elif "клавиатур" in hands or "нажима" in hands:
                activity = "набирает сообщение"

        # Актёр уже действует по следующему звену, а в занятии остался
        # длинный текст предыдущего действия.
        if (
            is_actor
            and action_text
            and len(activity) > 35
            and _norm(activity) != _norm(action_text)
        ):
            activity = action_text

        char["занятие"] = activity


def _apply_item_state(
    state: dict[str, Any],
    raw: Mapping[str, Any],
    characters: Any,
) -> None:
    owner_code, owner_text = _item_owner_from_logic(raw.get("у_кого"), characters)
    if "у_кого" in raw:
        state["у_кого"] = owner_code
    where = _text(raw.get("где"))
    if where:
        state["где"] = where
    elif owner_text:
        state["где"] = owner_text
    if _text(raw.get("состояние")):
        state["состояние"] = _text(raw.get("состояние"))


def _variant_group(code: str, cards: Mapping[str, Mapping[str, Any]]) -> str:
    """База вариации: ``c04`` → ``c01``, ``c10``/``c12`` → ``c08``."""
    card = cards.get(code) or {}
    base = _code(card.get("правила") or card.get("rules") or card.get("rules_code"))
    return base if base else code


def _variant_siblings(code: str, cards: Mapping[str, Mapping[str, Any]]) -> set[str]:
    group = _variant_group(code, cards)
    siblings: set[str] = set()
    for other, card in cards.items():
        if other == code:
            continue
        other_group = _code(card.get("правила") or card.get("rules") or card.get("rules_code"))
        if other == group or (other_group and other_group == group):
            siblings.add(other)
    return siblings


def _frames_from_links(
    logic: Mapping[str, Any], *, scene_number: int,
    characters: Any, items: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    cards = _character_cards(characters)
    item_entries = _item_entries(items)
    item_codes = {_code(item["код"]): _text(item["название"]) for item in item_entries}
    item_states = _initial_item_states(logic, item_entries, characters)
    for code, state in item_states.items():
        if not state.get("название"):
            state["название"] = item_codes.get(code, "")
    scene_rows: list[Any] = []
    raw_scenes = logic.get("сцены")
    if isinstance(raw_scenes, list):
        scene_rows = list(raw_scenes)
    elif isinstance(logic.get("единицы"), list):
        scene_rows = [logic]
    character_states: dict[str, dict[str, Any]] = {}
    initial: list[Any] = []
    if isinstance(logic.get("начальное_состояние"), Sequence):
        initial.extend(logic.get("начальное_состояние") or [])
    for scene in scene_rows:
        if isinstance(scene, Mapping):
            initial.extend(scene.get("начальное_состояние") or [])
    for raw in initial:
        if not isinstance(raw, Mapping):
            continue
        code = _code(raw.get("код") or raw.get("id"))
        # В начальном состоянии логики иногда лежит предмет (например,
        # терминал p08). Это не персонаж: переносим его в предметы.
        if code and code in item_states and code not in cards:
            item = item_states[code]
            where = _text(raw.get("место") or raw.get("где"))
            if where and not item.get("где"):
                item["где"] = where
            state_text = _text(raw.get("занятие") or raw.get("состояние"))
            if state_text and not item.get("состояние"):
                item["состояние"] = state_text
            if "виден" in raw:
                item["виден"] = bool(raw.get("виден"))
            continue
        state = _character_state(raw, cards, item_entries)
        character_states[_character_key(state["код"], state["имя"])] = state
    # Персонажи из реестра, которых сцена не назвала, в кадр не попадают.
    # Предметы сцены, не названные в логике, получают пустое состояние и
    # достраиваются пространственным агентом по паспорту локации.
    for code, name in item_codes.items():
        item_states.setdefault(code, {
            "код": code, "название": name, "где": "", "у_кого": None,
            "состояние": "", "виден": True,
        })
    present_codes = {_code(state.get("код")) for state in character_states.values()}
    for item in item_states.values():
        owner = _code(item.get("у_кого"))
        if owner and owner not in present_codes and not _text(item.get("где")):
            owner_name = _text((cards.get(owner) or {}).get("имя")) or owner
            item["где"] = f"при персонаже: {owner_name} (вне кадра)"
            item["виден"] = False
    for state in character_states.values():
        for code in state.get("держит") or []:
            target = item_states.get(code)
            if target is not None:
                target["у_кого"] = _code(state.get("код")) or None
                if not target.get("где"):
                    target["где"] = f"в руках {state.get('имя') or state['код']}"
    _sync_ownership(character_states, item_states)

    links: list[tuple[Mapping[str, Any], bool]] = []
    for link in logic.get("таймлайн") or []:
        if isinstance(link, Mapping):
            links.append((link, True))
    for scene in scene_rows:
        if not isinstance(scene, Mapping):
            continue
        for link in scene.get("единицы") or []:
            if isinstance(link, Mapping):
                links.append((link, False))
    frames: list[dict[str, Any]] = []
    current_chars = copy.deepcopy(character_states)
    current_items = copy.deepcopy(item_states)
    from app.services.plan_cinema import shot_inputs

    unit_backgrounds = shot_inputs.unit_backgrounds(logic)
    for position, (link, is_timeline) in enumerate(links, 1):
        order = link.get("порядок")
        if not isinstance(order, int):
            order = position
        actor_code = _code(link.get("код") if is_timeline else link.get("кто_код"))
        before_chars = copy.deepcopy(current_chars)
        before_items = copy.deepcopy(current_items)
        after_chars = copy.deepcopy(current_chars)
        after_items = copy.deepcopy(current_items)
        action = _text(link.get("что_делает"))

        before_raw = link.get("до") if not is_timeline else None
        after_raw: Any
        if is_timeline:
            actor_state = current_chars.get(_character_key(actor_code, ""))
            after_raw = {
                "место": link.get("место_после"),
                "поза": link.get("поза_после"),
                "взгляд": link.get("взгляд"),
                "держит": link.get("держит_после") or [],
                "виден": actor_state.get("виден", True) if isinstance(actor_state, Mapping) else True,
                "занятие": link.get("занятие", ""),
            }
        else:
            after_raw = link.get("после")

        # Звено персонажа: его до/после уточняют состояние. Остальные
        # присутствующие наследуются из предыдущего звена.
        char_key = _character_key(actor_code, link.get("кто") or link.get("имя"))
        siblings = (
            _variant_siblings(actor_code, cards)
            if actor_code and not actor_code.startswith("p")
            else set()
        )
        if actor_code and not actor_code.startswith("p"):
            if isinstance(before_raw, Mapping):
                base = before_chars.get(char_key)
                if base is not None:
                    before_chars[char_key] = _updated_character(
                        base, before_raw, cards, item_entries
                    )
                elif any(other in before_chars for other in siblings):
                    # В «до» остаётся прежняя версия персонажа: превращение
                    # происходит в этом звене, а не до него.
                    pass
                else:
                    before_chars[char_key] = _character_state(
                        {**dict(before_raw), "код": actor_code,
                         "имя": before_raw.get("имя") or link.get("кто")},
                        cards, item_entries,
                    )
            # В «после» новая вариация заменяет прежнюю, а не сосуществует с ней.
            for other in siblings:
                after_chars.pop(other, None)
            if isinstance(after_raw, Mapping):
                base = after_chars.get(char_key) or {}
                after_chars[char_key] = _updated_character(
                    {**base, "код": actor_code, "имя": link.get("кто") or base.get("имя")},
                    after_raw, cards, item_entries,
                )
            elif not is_timeline and link.get("кто"):
                # Вход или действие без явного "после": персонаж уже назван.
                after_chars.setdefault(char_key, _character_state(
                    {"код": actor_code, "имя": link.get("кто")}, cards, item_entries
                ))
        # Звено предмета: у предмета свои до/после (где, состояние, у_кого).
        if actor_code.startswith("p") or (isinstance(before_raw, Mapping) and "где" in before_raw):
            item_target = actor_code if actor_code.startswith("p") else ""
            if item_target:
                for raw, stations, chars in (
                    (before_raw, before_items, before_chars),
                    (after_raw, after_items, after_chars),
                ):
                    if not isinstance(raw, Mapping):
                        continue
                    item = stations.setdefault(item_target, {
                        "код": item_target, "название": item_codes.get(item_target, item_target),
                        "где": "", "у_кого": None, "состояние": "", "виден": True,
                    })
                    _apply_item_state(item, raw, characters)
                    if "у_кого" in raw:
                        _set_item_owner(stations, chars, item_target, item.get("у_кого"))
        # Надетое изделие следует за тем, кто его надел.
        if actor_code and not actor_code.startswith("p"):
            _wear_items_for_actor(
                actor_code, before_chars.get(char_key), before_chars, before_items
            )
            _wear_items_for_actor(
                actor_code, after_chars.get(char_key), after_chars, after_items
            )
        # Перенос/взятие/отпускание предмета персонажем.
        preferred = char_key if actor_code and not actor_code.startswith("p") else None
        _release_items(before_chars, after_chars, after_items, actor_code=actor_code)
        _sync_ownership(before_chars, before_items, preferred_holder=preferred)
        _sync_ownership(after_chars, after_items, preferred_holder=preferred)
        # Контакт с ушедшим/уложенным партнёром не должен оставаться в тексте.
        _repair_stale_contacts(before_chars)
        _repair_stale_contacts(after_chars)
        # Устаревшее «изучает карты»/«готовятся выйти»/«готовится набрать».
        _repair_occupations(
            after_chars, after_items, action=action, actor_code=actor_code
        )
        frames.append({
            "id": f"S{scene_number}-L{order}",
            "логика_порядок": order,
            "фон_код": unit_backgrounds.get(order, ""),
            "действие": action,
            "до": _normalize_side(before_chars, before_items),
            "после": _normalize_side(after_chars, after_items),
        })
        current_chars = after_chars
        current_items = after_items
    return frames


def frames_from_logic(
    logic: Any, *, scene_number: int, characters: Any, items: Any
) -> list[dict[str, Any]]:
    """Построить проверяемый каркас кадров: один кадр на звено логики."""
    if not isinstance(logic, Mapping):
        return []
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
        items = []
    return _frames_from_links(
        logic, scene_number=scene_number, characters=characters, items=list(items)
    )


def _entity_key(entry: Any, *, code_field: str, name_field: str = "") -> tuple[str, str]:
    if not isinstance(entry, Mapping):
        return ("", "")
    code = _code(entry.get(code_field))
    name = _norm(entry.get(name_field)) if name_field else ""
    return (code, name if not code else "")


def _merge_detail_entry(
    raw: Any, base: Mapping[str, Any], fields: Sequence[str]
) -> tuple[dict[str, Any] | None, list[str]]:
    problems: list[str] = []
    if not isinstance(raw, Mapping):
        return None, ["запись сущности должна быть объектом"]
    result = dict(base)
    for field in fields:
        value = _text(raw.get(field))
        if not value:
            problems.append(f"пустое поле {field}")
        else:
            result[field] = value
    return result, problems


def _transition_problems(
    frame: Mapping[str, Any], base: Mapping[str, Any], label: str
) -> list[str]:
    """Дешёвые проверки, которые ловят типовые ошибки модели.

    Каркас уже проверен сборкой; здесь ловим то, что модель добавила поверх:
    результат действия в «до», вопросы вместо геометрии и самопризнание
    «пространственно не согласовано».
    """
    problems: list[str] = []
    for side in ("до", "после"):
        base_chars = {
            _code(char.get("код")): char
            for char in (base.get(side) or {}).get("персонажи", [])
            if _code(char.get("код"))
        }
        for char in (frame.get(side) or {}).get("персонажи", []):
            code = _code(char.get("код"))
            text = " ".join(
                _text(char.get(field))
                for field in ("где", "поза", "корпус", "взгляд", "руки")
            )
            if "?" in text:
                problems.append(f"{label}.{side}.персонажи {code or char.get('имя')}: вопрос в описании")
            if "не согласовано" in _norm(text):
                problems.append(
                    f"{label}.{side}.персонажи {code or char.get('имя')}: "
                    "описание признаёт положение несогласованным"
                )
            base_char = base_chars.get(code)
            if base_char is None:
                continue
            base_pose = _norm(" ".join([_text(base_char.get("поза")), _text(base_char.get("руки"))]))
            both_down = "руки опущены" in base_pose or "руки свободно опущены" in base_pose
            if not both_down:
                continue
            model_text = _norm(" ".join([_text(char.get("поза")), _text(char.get("руки"))]))
            both_ok = bool(
                re.search(r"(?:обе|две)\s+руки[^.;]{0,25}опущ|руки\s+(?:свободно\s+)?опущены", model_text)
            )
            contact = re.search(
                r"(?:ладонь|кисть|рука|пальцы|предплечь)[^.;]{0,60}\b(?:на|за|в|у|под|над)\b",
                model_text,
            )
            if contact and not both_ok:
                problems.append(
                    f"{label}.{side}.персонажи {code}: в каркасе обе руки опущены, "
                    "а в ответе одна рука уже лежит/опирается/держится"
                )
                continue
            if any(marker in model_text for marker in ("опущ", "свиса", "вдоль тела", "не занят", "пуст")):
                continue
            problems.append(
                f"{label}.{side}.персонажи {code}: в каркасе руки опущены, "
                "а в ответе они уже заняты/подняты"
            )
        for item in (frame.get(side) or {}).get("предметы", []):
            text = " ".join(
                _text(item.get(field)) for field in ("где", "состояние")
            )
            if "?" in text:
                problems.append(
                    f"{label}.{side}.предметы {item.get('код')}: вопрос в описании"
                )
            if "не согласовано" in _norm(text):
                problems.append(
                    f"{label}.{side}.предметы {item.get('код')}: "
                    "описание признаёт положение несогласованным"
                )
    return problems


def validate_and_merge(
    payload: Any, base_frames: Sequence[Mapping[str, Any]]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Проверить ответ модели и слить его с проверенным каркасом.

    Состав, владение, ``держит`` и ``виден`` берутся из каркаса. Модель
    заполняет только геометрию/позу. Кадры идут строго по списку звеньев.
    """
    if not isinstance(payload, Mapping) or not isinstance(payload.get("кадры"), list):
        return [], ["нужен объект с массивом кадры"]
    raw_frames = payload["кадры"]
    if len(raw_frames) != len(base_frames):
        return [], [f"кадров {len(raw_frames)}, а звеньев логики {len(base_frames)}"]
    merged: list[dict[str, Any]] = []
    problems: list[str] = []
    for index, (raw_frame, base) in enumerate(zip(raw_frames, base_frames, strict=True), 1):
        label = f"кадр {index}"
        if not isinstance(raw_frame, Mapping):
            problems.append(f"{label}: должен быть объектом")
            continue
        base_id = _text(base.get("id"))
        raw_id = _text(raw_frame.get("id"))
        if raw_id and raw_id != base_id:
            problems.append(f"{label}: id {raw_id!r}, ожидался {base_id!r}")
            continue
        frame: dict[str, Any] = {
            "id": base_id,
            "логика_порядок": base.get("логика_порядок"),
            "фон_код": _text(base.get("фон_код")),
            "действие": base.get("действие") or "",
            "до": {},
            "после": {},
        }
        offered_code = _text(raw_frame.get("фон_код"))
        if offered_code and offered_code != frame["фон_код"] and frame["фон_код"]:
            problems.append(
                f"{label}: фон_код {offered_code!r} назначен не из Логики "
                f"(ожидался {frame['фон_код']!r})"
            )
            continue
        for side in ("до", "после"):
            raw_side = raw_frame.get(side)
            base_side = base.get(side)
            if not isinstance(raw_side, Mapping) or not isinstance(base_side, Mapping):
                problems.append(f"{label}.{side}: должен быть объектом")
                continue
            for kind, code_field, name_field, detail_fields in (
                ("персонажи", "код", "имя", _CHARACTER_DETAIL_FIELDS),
                ("предметы", "код", "название", _ITEM_DETAIL_FIELDS),
            ):
                base_entries = base_side.get(kind) or []
                raw_entries = raw_side.get(kind)
                if not isinstance(raw_entries, list):
                    problems.append(f"{label}.{side}.{kind}: должен быть списком")
                    continue
                base_map = {
                    _entity_key(entry, code_field=code_field, name_field=name_field): entry
                    for entry in base_entries
                }
                raw_map: dict[tuple[str, str], Mapping[str, Any]] = {}
                for entry in raw_entries:
                    key = _entity_key(entry, code_field=code_field, name_field=name_field)
                    if key in raw_map:
                        problems.append(f"{label}.{side}.{kind}: повтор сущности {key[0] or key[1]}")
                    raw_map[key] = entry
                missing = sorted(set(base_map) - set(raw_map))
                extra = sorted(set(raw_map) - set(base_map))
                if missing:
                    problems.append(f"{label}.{side}.{kind}: нет {missing}")
                if extra:
                    problems.append(f"{label}.{side}.{kind}: лишние {extra}")
                result: list[dict[str, Any]] = []
                for key, base_entry in base_map.items():
                    raw_entry = raw_map.get(key)
                    if raw_entry is None:
                        continue
                    entry, entry_problems = _merge_detail_entry(raw_entry, base_entry, detail_fields)
                    if entry is None:
                        problems.extend(f"{label}.{side}.{kind}: {item}" for item in entry_problems)
                        continue
                    problems.extend(
                        f"{label}.{side}.{kind} {key[0] or key[1]}: {item}"
                        for item in entry_problems
                    )
                    result.append(entry)
                frame[side][kind] = result
        problems.extend(_transition_problems(frame, base, label))
        merged.append(frame)
    return merged, problems


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _scene_prompt(
    master: str, *, scene: Any, location: Any, characters: Any, items: Any, frames: Any
) -> str:
    from app.services.plan_cinema import nodes

    values = {
        "СЦЕНА": _json(scene),
        "ЛОКАЦИЯ": _json(location),
        "ПЕРСОНАЖИ": _json(characters),
        "ПРЕДМЕТЫ": _json(items),
        "КАДРЫ": _json(frames),
    }
    prompt = nodes._render(master, **values)
    missing = []
    for name, value in values.items():
        if "{{" + name + "}}" in master:
            continue
        missing.append(f"{name}: {value}")
    if missing:
        prompt += "\n\nДанные:\n" + "\n".join(missing)
    return prompt


async def _generate_scene(
    project: Any, node_key: str, master: str, job: Mapping[str, Any],
    *, batch: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    from app.services.plan_cinema import nodes

    frames = list(batch) if batch is not None else list(job["base"])
    prompt = _scene_prompt(
        master,
        scene=job["scene_info"],
        location=job["location"],
        characters=job["characters"],
        items=job["items"],
        frames=frames,
    )
    accompany = "Подробные пространственные кадры по звеньям логики."
    problems: list[str] = []
    payload: Any = None
    for _attempt in range(2):
        payload = await nodes._ask_json(project, node_key, prompt, accompany)
        merged, problems = validate_and_merge(payload, frames)
        if not problems:
            return merged
        prompt += (
            "\n\n## Исправь\n\nПрошлый ответ не принят. Исправь ровно это:\n- "
            + "\n- ".join(problems[:20])
            + "\n\nПрошлый ответ:\n"
            + _json(payload)
        )
    raise RuntimeError(
        "Пространство не принято: " + "; ".join(problems[:8] or ["неизвестная ошибка"])
    )


async def _generate_scene_batched(
    project: Any, node_key: str, master: str, job: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Собрать сцену пачками, чтобы провайдер не обрывал длинный JSON."""
    from app.services.adaptive_batching import adaptive_ordered_batches
    from app.services.plan_cinema import nodes

    identity = {
        "version": "space-frames-v2",
        "scene": job["number"],
        "place": job["scene_info"],
        "location": job["location"],
        "characters": job["characters"],
        "items": job["items"],
        "frames": job["base"],
        "master": master,
        "model": nodes.node_llm_choice(project, node_key),
    }
    digest = hashlib.sha256(
        json.dumps(identity, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()
    checkpoint_dir = Path(project.data_dir) / "space-adaptive" / digest

    async def call(part: list[Mapping[str, Any]], _prior: list[Any]) -> list[dict[str, Any]]:
        return await _generate_scene(project, node_key, master, job, batch=part)

    parts = await adaptive_ordered_batches(
        job["base"],
        call=call,
        checkpoint_dir=checkpoint_dir,
        identity=identity,
        max_batch_size=MAX_BATCH_FRAMES,
    )
    frames = [frame for part in parts for frame in part]
    expected = [frame.get("id") for frame in job["base"]]
    received = [frame.get("id") for frame in frames]
    if received != expected:
        raise RuntimeError(
            "Пространство: после сборки пачек нарушен порядок кадров "
            f"({received[:5]} вместо {expected[:5]})"
        )
    return frames


async def run_space_frames(session: Any, project: Any, *, node_key: str) -> Any:
    """Выполнить ноду «Пространство»: логика → подробные кадры ``до``/``после``."""
    from app.services.plan_cinema import nodes

    apply = nodes._apply()
    spec = nodes.plan_cinema_node_spec(node_key)
    if spec is None:
        raise RuntimeError(f"{node_key}: нода не принадлежит plan_cinema")
    scenes = await apply.load_scenes(session, project)
    if not scenes:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет сцен — сначала «Сцены по плану»"
        )
    spatial_path = Path(project.data_dir) / "spatial-layout-v1.json"
    if not spatial_path.is_file():
        raise RuntimeError("Сначала запусти ноду «Локации»: пространственный план отсутствует")
    spatial_plan = json.loads(spatial_path.read_text(encoding="utf-8")).get("plan")
    if not isinstance(spatial_plan, Mapping):
        raise RuntimeError("Пространственный план локаций повреждён")
    registry = await apply.load_characters(session, project)
    scene_dicts = [nodes._scene_dict(frame) for frame in scenes]
    logics: list[dict[str, Any]] = []
    for frame in scenes:
        value = (getattr(frame, "attrs", None) or {}).get("логика_сцены")
        logics.append(dict(value) if isinstance(value, Mapping) else {})
    missing_logic = [
        int(scene.get("номер") or 0)
        for scene, logic in zip(scene_dicts, logics, strict=True)
        if not logic
    ]
    if missing_logic:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: сначала заверши «Логику» — "
            f"нет логики в сценах: {', '.join(map(str, missing_logic))}"
        )
    registry_items = build_item_registry(
        getattr(project, "item_descriptions", None) or [], scene_dicts, logics
    )
    master = nodes._read_master(project, node_key, spec)
    jobs: list[dict[str, Any]] = []
    for frame, scene, logic in zip(scenes, scene_dicts, logics, strict=True):
        number = int(scene.get("номер") or 0)
        if not logic:
            raise RuntimeError(
                f"#{getattr(project, 'id', '?')} {node_key}: сцена {number} — нет логики"
            )
        binding = (spatial_plan.get("scenes") or {}).get(str(number)) or {}
        location_id = _text(binding.get("location_id"))
        passport = (spatial_plan.get("locations") or {}).get(location_id)
        if not location_id or not isinstance(passport, Mapping):
            raise RuntimeError(
                f"#{getattr(project, 'id', '?')} {node_key}: сцена {number} — нет паспорта локации"
            )
        scene_items = list(scene.get("предметы") or [])
        items = items_for_scene(scene_items, logic, registry_items)
        base = frames_from_logic(
            logic, scene_number=number, characters=registry, items=items
        )
        if not base:
            raise RuntimeError(
                f"#{getattr(project, 'id', '?')} {node_key}: сцена {number} — в логике нет звеньев"
            )
        scene_character_rows: dict[tuple[str, str], dict[str, str]] = {}
        for base_frame in base:
            for side in ("до", "после"):
                for character in base_frame[side]["персонажи"]:
                    scene_character_rows.setdefault(
                        (_code(character.get("код")), _text(character.get("имя"))),
                        {"код": _code(character.get("код")), "имя": _text(character.get("имя"))},
                    )
        # Дочерние фоны нужны пространственному агенту: кадр знает свой фон_код,
        # а что именно видно в этой зоне — берётся из объявления Logic.
        from app.services.plan_cinema import shot_inputs

        scene_record = next(
            (
                row
                for row in shot_inputs.scene_records(logic)
                if int(row.get("номер") or 0) == number
            ),
            {},
        )
        children = [
            dict(child)
            for child in (scene_record.get("дочерние_фоны") or [])
            if isinstance(child, Mapping)
        ]
        root_code = _text(scene_record.get("код_локации")) or location_id
        location_payload: dict[str, Any] = {
            "код": root_code,
            "location_id": location_id,
            "паспорт": dict(passport),
        }
        if children:
            location_payload["дочерние_фоны"] = children
        jobs.append({
            "scene": {"id": str(frame.uuid), "номер": number},
            "number": number,
            "scene_uuid": str(frame.uuid),
            "scene_info": {
                "номер": number,
                "место": scene.get("место") or "",
            },
            "location": location_payload,
            "characters": list(scene_character_rows.values()),
            "items": items,
            "base": base,
        })

    results: dict[str, Any] = {}

    async def worker(job: dict[str, Any]) -> dict[str, Any]:
        from loguru import logger

        logger.info(
            "[#{}] {}: сцена {}, звеньев {}",
            getattr(project, "id", "?"),
            node_key,
            job["number"],
            len(job["base"]),
        )
        frames = await _generate_scene_batched(project, node_key, master, job)
        return {
            "scene_uuid": job["scene_uuid"],
            "number": job["number"],
            "frames": frames,
        }

    async def commit(result: dict[str, Any]) -> None:
        await apply.write_scene_attrs(
            session,
            project,
            result["scene_uuid"],
            {SPACE_ATTR: result["frames"]},
        )
        await session.commit()
        results[str(result["number"])] = {
            "кадры": result["frames"],
        }

    size, stagger = nodes._parallel_limits(project)
    await nodes._run_in_batches(
        jobs,
        worker,
        commit,
        size=max(1, size),
        stagger=stagger,
        project_id=getattr(project, "id", "?"),
        node_key=node_key,
        label=lambda job: job["number"],
        rolling=True,
    )
    artifact = apply.save_artifact(project, node_key, ARTIFACT_SPACE, {"сцены": results})
    total = sum(len(value.get("кадры") or []) for value in results.values())
    return nodes.NodeResult(
        reply_text=f"Пространство: сцен {len(results)}, звеньев-кадров {total}",
        output_paths=[artifact],
    )


__all__ = [
    "ARTIFACT_SPACE",
    "SPACE_ATTR",
    "build_item_registry",
    "character_code_for_name",
    "frames_from_logic",
    "item_code_for_name",
    "item_names_for_scene",
    "items_for_scene",
    "run_space_frames",
    "validate_and_merge",
]
