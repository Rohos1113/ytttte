"""Приём сценария в произвольной форме и логичные кадры (Intake v1).

Чистые функции без БД и без вызовов модели:

* ``normalize_intake`` — приводит ответ модели к каноническому виду:
  сцены, коды ``cNN``/``pNN``/``loc_*``, единицы, режимы ``готово/частично/задача``,
  задачи и покрытие. Коды назначает приёмщик (как и требует контракт),
  а не модель: ответ модели может ссылаться на имена или свои коды — они
  переводятся в канонические.
* ``clean_spoken_text`` — оставляет только произносимые слова: снимает тире,
  кавычки и ремарки по краям, чтобы готовый текст проходил ``R-DLG-VO``.
* ``speech_needs_llm`` / ``build_scene_speech`` — собирает ``речь`` сцены:
  готовые реплики копируются без LLM, задачи и эмоции отдаются Диалогам.

Модуль намеренно не знает про SQLAlchemy/ORM: его можно тестировать отдельно,
а обработчики нод в ``nodes.py`` отвечают только за чтение/запись.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from typing import Any

INTAKE_VERSION = "intake-1"

UNIT_TYPES = ("установление", "действие", "реплика", "монолог", "переход")
NEED_MODES = ("готово", "частично", "задача")

_CHAR_CODE_RE = re.compile(r"^c\d{2,}$")
_ITEM_CODE_RE = re.compile(r"^p\d{2,}$")
_LOC_CODE_RE = re.compile(r"^loc_[a-z0-9_]+$")

_LEAD_DASH_RE = re.compile(r"^\s*[—–\-]{1,2}\s*")
_LEAD_REMARK_RE = re.compile(r"^\s*(?:\([^()]*\)|\[[^\[\]]*\])\s*")
_QUOTE_PAIRS = (('"', '"'), ("«", "»"), ("“", "”"), ("„", "“"), ("'", "'"), ("‘", "’"))


def _text(value: Any) -> str:
    return str(value or "").strip()


def _digest(value: Any) -> str:
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


def clean_spoken_text(text: Any) -> str:
    """Только произносимые слова: без тире, кавычек и ремарок по краям.

    Внутренние тире/кавычки и слова автора не вырезаются: это часть реплики,
    а не разметка. Если после очистки ничего не осталось — возвращается "".
    """
    s = _text(text)
    if not s:
        return ""
    for _ in range(4):
        before = s
        s = _LEAD_DASH_RE.sub("", s).strip()
        s = _LEAD_REMARK_RE.sub("", s).strip()
        for left, right in _QUOTE_PAIRS:
            if s.startswith(left) and s.endswith(right) and len(s) > len(left) + len(right):
                inner = s[len(left) : len(s) - len(right)].strip()
                if inner:
                    s = inner
                    break
        if s == before:
            break
    # R-DLG-VO отдельно запрещает реплику целиком в кавычках; после снятия
    # пар кавычек в начале/конце остаётся чистый текст.
    return s.strip()


# ── Коды и сущности ─────────────────────────────────────────────────────────


class _CodeBook:
    """Канонические коды по первому появлению: c01…, p01…, loc_…."""

    def __init__(self, prefix: str, start: int = 1, width: int = 2) -> None:
        self.prefix = prefix
        self.width = width
        self._next = start
        self._by_key: dict[str, str] = {}
        self._aliases: dict[str, str] = {}

    def resolve(self, raw_key: Any, assign: bool = True) -> str:
        key = self._norm(raw_key)
        if not key:
            return ""
        if key in self._aliases:
            return self._aliases[key]
        if assign:
            code, _ = self.add(raw_key)
            return code
        return ""

    def add(self, raw_key: Any) -> tuple[str, bool]:
        key = self._norm(raw_key)
        if not key:
            return "", False
        if key in self._by_key:
            return self._by_key[key], False
        code = f"{self.prefix}{self._next:0{self.width}d}"
        self._next += 1
        self._by_key[key] = code
        self._aliases[key] = code
        return code, True

    def alias(self, raw_key: Any, code: str) -> None:
        key = self._norm(raw_key)
        if key and code:
            self._aliases[key] = code
            self._by_key.setdefault(key, code)

    def known(self) -> list[str]:
        return list(self._by_key.values())

    @staticmethod
    def _norm(value: Any) -> str:
        return _text(value).casefold()


def _location_slug(value: Any) -> str:
    """``loc_`` + латиница/цифры; кириллица — через простую транслитерацию."""
    raw = _text(value)
    if not raw:
        return ""
    table = {
        "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
        "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
        "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
        "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
        "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    }
    out = "".join(table.get(ch, ch) for ch in raw.casefold())
    out = re.sub(r"[^a-z0-9]+", "_", out).strip("_")
    return out[:48]


def location_code(raw: Any, fallback: str = "") -> str:
    """Привести код места к ``loc_*``; пусто/непригодно — fallback."""
    value = _text(raw)
    if value.startswith("loc_"):
        slug = _location_slug(value[4:])
        return f"loc_{slug}" if slug else ""
    slug = _location_slug(value)
    if slug:
        return f"loc_{slug}"
    fb = _text(fallback)
    if fb.startswith("loc_"):
        return fb
    return ""


# ── Разбор ответа модели ────────────────────────────────────────────────────


def _first(*values: Any) -> Any:
    for value in values:
        if value is not None and value != "":
            return value
    return None


def _as_scenes(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = payload.get("сцены")
    if raw is None:
        raw = payload.get("scenes")
    if isinstance(raw, Mapping):
        items: list[Any] = []
        for key, value in raw.items():
            if isinstance(value, Mapping):
                item = dict(value)
                item.setdefault("номер", key)
                if isinstance(item.get("номер"), str) and item["номер"].strip().isdigit():
                    item["номер"] = int(item["номер"].strip())
                items.append(item)
        raw = items
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    out: list[dict[str, Any]] = []
    for index, value in enumerate(raw, 1):
        if not isinstance(value, Mapping):
            continue
        item = dict(value)
        number = _first(item.get("номер"), item.get("number"), index)
        try:
            item["номер"] = int(number)
        except (TypeError, ValueError):
            item["номер"] = index
        out.append(item)
    out.sort(key=lambda item: int(item.get("номер") or 0))
    # Перенумерация по порядку, без дыр и дублей.
    for index, item in enumerate(out, 1):
        item["номер"] = index
    return out


def _need_of(scene: Mapping[str, Any]) -> dict[str, Any]:
    need = scene.get("нужно")
    return dict(need) if isinstance(need, Mapping) else {}


def _normalize_units(
    scene: Mapping[str, Any],
    chars: _CodeBook,
    items: _CodeBook,
    item_names: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    raw = scene.get("единицы")
    if raw is None:
        raw = scene.get("units")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    units: list[dict[str, Any]] = []
    for index, value in enumerate(raw, 1):
        if not isinstance(value, Mapping):
            continue
        unit = dict(value)
        unit["порядок"] = index
        unknown_items: list[str] = []
        order = _first(unit.get("бит"), unit.get("beat"))
        try:
            unit["бит"] = max(1, int(order or 1))
        except (TypeError, ValueError):
            unit["бит"] = 1
        kind = _text(_first(unit.get("тип"), unit.get("type")))
        unit["тип"] = kind if kind in UNIT_TYPES else "действие"

        # Актёр кадра (не обязательно говорящий).
        subject_raw = _first(unit.get("кто"), unit.get("кто_код"), unit.get("actor"))
        speaker_raw = ""
        speech = unit.get("слова")
        if isinstance(speech, Mapping):
            speech = dict(speech)
            speaker_raw = _text(_first(speech.get("кто"), speech.get("speaker")))
            subject_raw = subject_raw or speaker_raw
        actor_code = ""
        # Актёр только из заявленных в нужно.персонажи: клоны/копии и
        # самовольно придуманные имена не должны становиться персонажами.
        if subject_raw and _text(unit.get("субъект") or "").casefold() in ("", "персонаж", "человек") or subject_raw and _CHAR_CODE_RE.match(_text(subject_raw)):
            actor_code = chars.resolve(subject_raw, assign=False)
        unit["кто_код"] = actor_code
        if actor_code:
            unit["кто"] = _text(unit.get("кто") or subject_raw)
        else:
            unit["кто"] = _text(unit.get("кто") or "")

        # Предметы: принимаем имена, коды или объекты. В кадре храним имена
        # (как в Frame.attrs["предметы"]); коды — в предметы_коды и нужно.
        # Ссылки-коды старых образцов переводим в канонические коды и имена.
        names_map = item_names if item_names is not None else {}
        scene_items: list[str] = []
        scene_item_codes: list[str] = []
        raw_items = unit.get("предметы")
        if isinstance(raw_items, Sequence) and not isinstance(raw_items, (str, bytes)):
            for raw_item in raw_items:
                raw_code = ""
                raw_name = ""
                if isinstance(raw_item, Mapping):
                    raw_code = _text(_first(raw_item.get("код"), raw_item.get("code")))
                    raw_name = _text(_first(raw_item.get("название"), raw_item.get("name")))
                else:
                    value = _text(raw_item)
                    if _ITEM_CODE_RE.match(value):
                        raw_code = value
                    else:
                        raw_name = value
                if not raw_name and not raw_code:
                    continue
                canonical = ""
                if raw_name:
                    # Только предметы, заявленные в нужно.предметы. Раньше
                    # любое упоминание в кадре молча заводило новый pNN —
                    # отсюда 45 «предметов» в логике против 7 реальных.
                    canonical = items.resolve(raw_name, assign=False)
                elif raw_code:
                    canonical = items.resolve(raw_code, assign=False)
                if raw_code and canonical:
                    items.alias(raw_code, canonical)
                if not canonical:
                    unknown_items.append(raw_name or raw_code)
                    continue
                name = raw_name or names_map.get(canonical, "") or raw_code
                if raw_name and canonical:
                    names_map.setdefault(canonical, raw_name)
                if not name:
                    continue
                if canonical:
                    scene_item_codes.append(canonical)
                if name.casefold() not in {n.casefold() for n in scene_items}:
                    scene_items.append(name)
        unit["предметы"] = scene_items
        unit["предметы_коды"] = list(dict.fromkeys(scene_item_codes))
        if unknown_items:
            unit["предметы_вне_реестра"] = list(dict.fromkeys(unknown_items))

        if isinstance(speech, Mapping):
            speech = dict(speech)
            mode = _text(_first(speech.get("режим"), speech.get("mode")))
            text = clean_spoken_text(_first(speech.get("текст"), speech.get("text")))
            task = _text(_first(speech.get("задача"), speech.get("task")))
            if not mode:
                mode = "готово" if text else ("задача" if task else "")
            if mode not in ("готово", "задача"):
                mode = "готово" if text else "задача"
            if mode == "готово" and not text:
                # Модель не дала слов, но и задачи нет: подстрахуемся задачей.
                mode, task = "задача", (task or "произнести реплику по кадру")
            who_raw = _text(_first(speech.get("кто"), speech.get("speaker"), subject_raw))
            who = chars.resolve(who_raw or actor_code, assign=False) if (who_raw or actor_code) else ""
            if not who:
                raise ValueError(
                    f"сцена {scene.get('номер')}: реплика #{index} без говорящего "
                    "(нужен персонаж из нужно.персонажи)"
                )
            to_raw = _text(_first(speech.get("кому"), speech.get("to"), speech.get("адресат")))
            to = chars.resolve(to_raw, assign=False) if to_raw else ""
            # Адресата не заводим самовольно: он должен быть в нужно.персонажи
            # (иначе получится персонаж из одного упоминания).
            speech["режим"] = mode
            speech["кто"] = who
            speech["кому"] = to or to_raw
            speech["текст"] = text if mode == "готово" else ""
            speech["задача"] = task if mode == "задача" else ""
            speech["эмоция"] = _text(speech.get("эмоция") or speech.get("emotion"))
            quote = _text(_first(speech.get("цитата"), speech.get("quote")))
            if quote:
                speech["источник"] = {"цитата": quote}
            unit["слова"] = speech
            if unit["тип"] not in ("реплика", "монолог"):
                unit["тип"] = "реплика"
            if not unit.get("субъект"):
                unit["субъект"] = "персонаж"
            unit["кто_код"] = actor_code or who
            if not unit.get("кто"):
                unit["кто"] = _text(speech.get("кто"))

        unit["что_делает"] = _text(_first(unit.get("что_делает"), unit.get("действие"), unit.get("action")))
        unit["до"] = _text(unit.get("до"))
        unit["после"] = _text(unit.get("после"))
        units.append(unit)
    return units


def _normalize_items_needs(
    scene: Mapping[str, Any],
    scene_no: int,
    items: _CodeBook,
    item_names: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    need = _need_of(scene)
    raw = need.get("предметы")
    names_map = item_names if item_names is not None else {}
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        for value in raw:
            if isinstance(value, Mapping):
                entry = dict(value)
                old_code = _text(_first(entry.get("код"), entry.get("code")))
                name = _text(_first(entry.get("название"), entry.get("name")))
            else:
                value_text = _text(value)
                old_code = value_text if _ITEM_CODE_RE.match(value_text) else ""
                name = "" if old_code else value_text
                entry = {"название": name}
            if not name and not old_code:
                continue
            if not name and old_code:
                # Запись по одному коду: имя подставим, если код уже известен.
                canonical = items.resolve(old_code, assign=False)
                name = names_map.get(canonical, "") if canonical else ""
            if not name:
                continue
            key = name.casefold()
            if key in seen:
                if old_code:
                    canonical = items.resolve(name)
                    items.alias(old_code, canonical)
                continue
            seen.add(key)
            code = items.resolve(name)
            if old_code:
                items.alias(old_code, code)
            names_map.setdefault(code, name)
            entry["код"] = code
            entry["название"] = name
            entry.setdefault("режим", "готово" if entry.get("готово") else "задача")
            entry.setdefault("описание", "")
            entry.setdefault("задача", "" if entry.get("режим") == "готово" else "описание по кадру")
            entry["сцены"] = sorted(set([*(entry.get("сцены") or []), scene_no]))
            out.append(entry)
    return out


def _normalize_place_need(
    scene: Mapping[str, Any],
    scene_no: int,
    places: _CodeBook,
    fallback_code: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Одна корневая локация на сцену; зоны/дубли не становятся локациями.

    ``нужно.места`` хранит только корень сцены (и только его). Зоны/части
    описываются в ``обстановка``/паспорте, а не отдельными loc_-кодами.
    """
    need = _need_of(scene)
    raw = need.get("места")
    place = _text(_first(scene.get("место"), scene.get("location")))
    code = location_code(
        _first(scene.get("код_локации"), scene.get("location_id")),
        fallback=fallback_code,
    )
    entries: list[dict[str, Any]] = []
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        for value in raw:
            if not isinstance(value, Mapping):
                continue
            entry = dict(value)
            name = _text(_first(entry.get("название"), entry.get("name")))
            if not name and not place:
                continue
            name = name or place
            entry_code = location_code(
                _first(entry.get("код"), entry.get("code")), fallback=code or fallback_code
            )
            if not entry_code:
                entry_code = fallback_code
            # Оставляем только корень сцены. Раньше сюда попадали все
            # упомянутые в сцене зоны/старые коды — 26 «локаций» на 10 сцен.
            if code and entry_code != code:
                continue
            entry["код"] = entry_code
            entry["название"] = name
            entry.setdefault("режим", "готово" if entry.get("готово") else "задача")
            entry.setdefault("задача", "" if entry.get("режим") == "готово" else "паспорт места")
            entry["сцены"] = sorted(set([*(entry.get("сцены") or []), scene_no]))
            entries.append(entry)
            if not code:
                code = entry_code
            if not place:
                place = name
    if not place:
        place = f"место сцены {scene_no}"
    if not code:
        code = fallback_code
    entry = {
        "код": code,
        "название": place,
        "режим": "частично",
        "задача": "достроить паспорт места: стены, входы, окна, мебель, стороны света",
        "сцены": [scene_no],
    }
    if not any(_text(item.get("код")) == code for item in entries):
        entries.insert(0, entry)
    # Имя корня из нужно.места (короткое каноническое) не подменяем длинным
    # «место»: описание места остаётся в поле «место», имя — в «название».
    return {"место": place, "код_локации": code}, entries


def _normalize_characters(
    scenes: list[dict[str, Any]],
) -> tuple[dict[str, list[dict[str, Any]]], dict[int, str]]:
    """Канонические персонажи: глобальные c01…, дети-вариации через родителя.

    Персонажи берутся ТОЛЬКО из ``нужно.персонажи``. Актёры из единиц не
    создают новых карточек: клон/копия/самовольное имя из кадра не должны
    становиться персонажем. Дочерняя вариация несёт ``родитель`` (код или
    имя основы) и ``что_изменилось``; её правила в касте — только код основы.
    """
    chars = _CodeBook("c")
    per_scene_need: dict[str, list[dict[str, Any]]] = {}
    per_scene_codes: dict[int, str] = {}

    raw_by_scene: dict[int, list[dict[str, Any]]] = {}
    all_entries: list[dict[str, Any]] = []
    for scene in scenes:
        no = int(scene.get("номер") or 0)
        need = _need_of(scene)
        raw = need.get("персонажи")
        entries: list[dict[str, Any]] = []
        if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            for value in raw:
                if isinstance(value, Mapping):
                    entry = dict(value)
                else:
                    entry = {"имя": _text(value)}
                name = _text(_first(entry.get("имя"), entry.get("name"), entry.get("кто")))
                old_code = _text(_first(entry.get("код"), entry.get("code")))
                if not name and old_code:
                    name = old_code
                if not name or _CHAR_CODE_RE.match(name):
                    # Имя-код без человека — не персонаж (валидатор это ловит).
                    continue
                entry["имя"] = name
                entry["_old_code"] = old_code
                entries.append(entry)
                all_entries.append(entry)
                chars.resolve(name)
                if old_code:
                    chars.alias(old_code, chars.resolve(name))
        raw_by_scene[no] = entries

    # Родители разрешаются после того, как все имена/коды батча зарегистрированы.
    for entry in all_entries:
        raw_parent = _text(
            _first(entry.get("родитель"), entry.get("parent"), entry.get("основа"))
        )
        if raw_parent:
            pcode = chars.resolve(raw_parent, assign=False)
            entry["родитель"] = pcode or raw_parent
            entry["что_изменилось"] = _text(
                _first(
                    entry.get("что_изменилось"),
                    entry.get("изменение"),
                    entry.get("признак"),
                )
            )
        else:
            entry["родитель"] = ""
            entry["что_изменилось"] = ""

    for scene in scenes:
        no = int(scene.get("номер") or 0)
        entries = raw_by_scene.get(no, [])
        by_name: dict[str, dict[str, Any]] = {}
        for entry in entries:
            name = _text(entry.get("имя"))
            code = chars.resolve(name)
            item = dict(entry)
            item.pop("_old_code", None)
            item["код"] = code
            item["имя"] = name
            item["родитель"] = _text(entry.get("родитель"))
            item["что_изменилось"] = _text(entry.get("что_изменилось"))
            item.setdefault("роль", "")
            item.setdefault("режим", "задача")
            item.setdefault("готово", {})
            item.setdefault("задача", "внешность, роль, характер и голос")
            item["сцены"] = sorted(set([*(item.get("сцены") or []), no]))
            by_name[name.casefold()] = item
        per_scene_need[str(no)] = list(by_name.values())
        per_scene_codes[no] = ",".join(sorted({item["код"] for item in by_name.values()}))

    return per_scene_need, per_scene_codes


def _normalize_tasks(
    scenes: list[dict[str, Any]],
    need_by_scene: dict[str, dict[str, list[dict[str, Any]]]],
) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for scene in scenes:
        no = int(scene.get("номер") or 0)
        raw = scene.get("задачи")
        tasks: list[dict[str, Any]] = []
        if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            for value in raw:
                if isinstance(value, Mapping):
                    item = dict(value)
                    task_id = _text(_first(item.get("ид"), item.get("id")))
                    if not task_id:
                        continue
                    tasks.append(item)
        if tasks:
            out[str(no)] = tasks
            continue
        need = need_by_scene.get(str(no), {})
        for kind, prefix in (("персонажи", "c"), ("предметы", "i"), ("места", "l")):
            for entry in need.get(kind, []):
                mode = _text(entry.get("режим"))
                if mode not in ("частично", "задача"):
                    continue
                code = _text(entry.get("код"))
                tail = code[1:] if code and code[0] in "cpl" else code
                raw_task = entry.get("задача")
                goal = (
                    _text(raw_task.get("что") if isinstance(raw_task, Mapping) else raw_task)
                    or ("описание" if kind == "предметы" else "достроить данные")
                )
                tasks.append(
                    {
                        "ид": f"s{no}-{prefix}-{tail}",
                        "кому": kind,
                        "цель": goal,
                        "режим": mode,
                        "код": code,
                    }
                )
        out[str(no)] = tasks
    return out


def normalize_intake(payload: Any, source_text: str) -> dict[str, Any]:
    """Ответ модели → канонический артефакт ``scene_logic.json``.

    Требует минимум: непустой список сцен, в каждой — хотя бы одна единица.
    Всё остальное (коды, состав сцены, задачи, покрытие) достраивается
    детерминированно; коды назначает приёмщик по первому появлению.
    """
    if not isinstance(payload, Mapping):
        raise ValueError("логика-приём: ответ модели — не JSON-объект")
    source = _text(source_text)
    scenes = _as_scenes(payload)
    if not scenes:
        raise ValueError(
            "логика-приём: в ответе нет сцен (нужен объект «сцены» с 1+ сценой)"
        )

    chars_need, _ = _normalize_characters(scenes)
    items = _CodeBook("p")
    item_names: dict[str, str] = {}
    places = _CodeBook("loc", width=1)

    normalized_scenes: dict[str, dict[str, Any]] = {}
    all_units = 0
    ready_count = 0
    task_count = 0
    beat_count = 0
    for scene in scenes:
        no = int(scene.get("номер") or 0)
        fallback_loc = f"loc_scene_{no}"
        place_info, place_entries = _normalize_place_need(scene, no, places, fallback_loc)
        item_entries = _normalize_items_needs(scene, no, items, item_names)
        units = _normalize_units(scene, chars_need_book(chars_need), items, item_names)
        scene_chars = chars_need.get(str(no), [])
        # Состав сцены — по заявленным в нужно (уже с каноническими кодами).
        char_codes = sorted({_text(entry.get("код")) for entry in scene_chars if _text(entry.get("код"))})
        # Актёры из единиц не создают новых персонажей: только заявленные в
        # нужно.персонажи (клоны/копии/самовольные имена не становятся кастом).
        char_codes.sort(key=lambda item: int(item[1:]) if item[1:].isdigit() else 999)

        # Предметы сцены — ТОЛЬКО заявленные в нужно.предметы. Ничего не
        # достраиваем из упоминаний в кадрах: иначе логика объявляет десятки
        # «предметов», которых по факту нет.
        names: list[str] = []
        known_item_names: set[str] = set()
        for entry in item_entries:
            name = _text(entry.get("название"))
            if name and name.casefold() not in known_item_names:
                known_item_names.add(name.casefold())
                names.append(name)
        for unit in units:
            kept_names: list[str] = []
            for raw_name in unit.get("предметы") or []:
                name = _text(raw_name)
                if not name:
                    continue
                if name.casefold() not in known_item_names:
                    unit.setdefault("предметы_вне_реестра", []).append(name)
                    continue
                if name.casefold() not in {n.casefold() for n in kept_names}:
                    kept_names.append(name)
            unit["предметы"] = kept_names
            unit["предметы_коды"] = [
                code
                for code, name in item_names.items()
                if name.casefold() in {n.casefold() for n in kept_names}
            ]

        # Корень локации: фон_код каждого кадра — только корень сцены (зоны
        # и старые коды вроде loc_ruined_temple не смешиваются с локациями).
        root_code = place_info["код_локации"]
        for unit in units:
            raw_fc = _text(unit.get("фон_код"))
            fc = location_code(raw_fc) if raw_fc else ""
            if raw_fc and fc != root_code:
                unit["фон_код_исходный"] = raw_fc
            unit["фон_код"] = root_code

        raw_scene_text = _text(scene.get("сцена"))
        raw_event = _text(_first(scene.get("событие"), scene.get("event")))
        if not raw_event:
            first = next((u for u in units if _text(u.get("что_делает"))), None)
            if first:
                actor = _text(first.get("кто"))
                action = _text(first.get("что_делает"))
                raw_event = " ".join(part for part in (actor, action) if part)[:120]
            if not raw_event:
                raw_event = f"Сцена {no}"
        if not raw_scene_text:
            raw_scene_text = raw_event
        beats_raw = scene.get("биты")
        beats: list[dict[str, Any]] = []
        if isinstance(beats_raw, Sequence) and not isinstance(beats_raw, (str, bytes)):
            for index, value in enumerate(beats_raw, 1):
                if not isinstance(value, Mapping):
                    continue
                beat = dict(value)
                beat["бит"] = int(_first(beat.get("бит"), beat.get("beat"), index) or index)
                beats.append(beat)
        beat_count += len({int(u.get("бит") or 1) for u in units})
        all_units += len(units)
        for unit in units:
            speech = unit.get("слова") if isinstance(unit.get("слова"), Mapping) else None
            if not speech:
                continue
            if _text(speech.get("режим")) == "готово":
                ready_count += 1
            elif _text(speech.get("режим")) == "задача":
                task_count += 1

        need_block = {
            "персонажи": scene_chars,
            "предметы": item_entries,
            "места": place_entries,
            "проёмы": list(scene.get("проёмы") or []) if isinstance(scene.get("проёмы"), list) else [],
        }
        # Задачи по сущностям достраиваем после того, как состав сцены собран.
        scene_tasks_raw = scene.get("задачи")
        tasks: list[dict[str, Any]] = []
        if isinstance(scene_tasks_raw, Sequence) and not isinstance(scene_tasks_raw, (str, bytes)):
            for value in scene_tasks_raw:
                if isinstance(value, Mapping) and _text(_first(value.get("ид"), value.get("id"))):
                    tasks.append(dict(value))
        if not tasks:
            for kind, prefix in (("персонажи", "c"), ("предметы", "i"), ("места", "l")):
                for index, entry in enumerate(need_block[kind], 1):
                    mode = _text(entry.get("режим"))
                    if mode not in ("частично", "задача"):
                        continue
                    code = _text(entry.get("код"))
                    raw_task = entry.get("задача")
                    goal = _text(raw_task.get("что") if isinstance(raw_task, Mapping) else raw_task) or "достроить"
                    tasks.append(
                        {
                            "ид": f"s{no}-{prefix}-{index:02d}",
                            "кому": kind,
                            "цель": goal,
                            "режим": mode,
                            "код": code,
                        }
                    )

        normalized_scenes[str(no)] = {
            "номер": no,
            "сцена": raw_scene_text,
            "событие": raw_event,
            "место": place_info["место"],
            "код_локации": place_info["код_локации"],
            "персонажи": char_codes,
            "предметы": names,
            "обстановка": scene.get("обстановка") or {},
            "начальное_состояние": scene.get("начальное_состояние") or scene.get("initial_state") or [],
            "проёмы": scene.get("проёмы") or [],
            "биты": beats,
            "единицы": units,
            "нужно": need_block,
            "задачи": tasks,
            "после_сцены": scene.get("после_сцены") or [],
            "примечание": _text(scene.get("примечание")),
            "источник_фрагменты": [
                quote
                for quote in (
                    _text(unit.get("источник", {}).get("цитата"))
                    if isinstance(unit.get("источник"), Mapping)
                    else ""
                    for unit in units
                )
                if quote
            ],
        }

    artifact = {
        "версия": INTAKE_VERSION,
        "источник": {
            "длина": len(source),
            "хэш": _digest(source),
            "режим_речи": "дословно",
            "сцен": len(normalized_scenes),
        },
        "сцены": normalized_scenes,
        "покрытие": {
            "сцен": len(normalized_scenes),
            "единиц": all_units,
            "битов": beat_count,
            "реплик_готово": ready_count,
            "реплик_задача": task_count,
        },
    }
    return artifact


def chars_need_book(need_by_scene: Mapping[str, list[dict[str, Any]]]) -> _CodeBook:
    """Книга кодов по уже нормализованным персонажам сцен."""
    book = _CodeBook("c")
    for entries in need_by_scene.values():
        for entry in entries:
            code = _text(entry.get("код"))
            name = _text(entry.get("имя"))
            if not code or not name:
                continue
            # Резервируем канонический код (c01…) и алиас имени.
            if code.startswith("c") and code[1:].isdigit():
                book._next = max(book._next, int(code[1:]) + 1)
            book.alias(name, code)
            book.alias(code, code)
    return book


# ── Речь: готовые слова и задачи/эмоции ─────────────────────────────────────


def speech_units(scene: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Единицы с речью в порядке кадров."""
    units = scene.get("единицы")
    if not isinstance(units, Sequence) or isinstance(units, (str, bytes)):
        return []
    out = [
        unit
        for unit in units
        if isinstance(unit, Mapping) and isinstance(unit.get("слова"), Mapping)
    ]
    out.sort(key=lambda unit: int(unit.get("порядок") or 0))
    return out


def speech_needs_llm(scene: Mapping[str, Any]) -> bool:
    """Нужна ли модель Диалогам: есть задача или не готова эмоция."""
    for unit in speech_units(scene):
        speech = unit["слова"]
        mode = _text(speech.get("режим")) or "готово"
        if mode == "задача":
            return True
        if mode == "готово" and not _text(speech.get("эмоция")):
            return True
    return False


def speech_prompt_payload(scene: Mapping[str, Any]) -> dict[str, Any]:
    """Компактный вход для промта Диалогов: только то, что нужно модели."""
    chars = scene.get("нужно", {}).get("персонажи", []) if isinstance(scene.get("нужно"), Mapping) else []
    names = {_text(item.get("код")): _text(item.get("имя")) for item in chars if isinstance(item, Mapping)}
    lines: list[dict[str, Any]] = []
    for unit in speech_units(scene):
        speech = unit["слова"]
        mode = _text(speech.get("режим")) or "готово"
        item: dict[str, Any] = {
            "порядок": int(unit.get("порядок") or 0),
            "режим": mode,
            "кто": _text(speech.get("кто")),
            "кто_имя": names.get(_text(speech.get("кто")), ""),
            "кому": _text(speech.get("кому")),
            "кому_имя": names.get(_text(speech.get("кому")), ""),
            "эмоция_источника": _text(speech.get("эмоция")),
        }
        if mode == "готово":
            item["текст_готовый"] = clean_spoken_text(speech.get("текст"))
            item["цитата"] = _text(
                speech.get("источник", {}).get("цитата") if isinstance(speech.get("источник"), Mapping) else ""
            )
        else:
            item["задача"] = _text(speech.get("задача"))
            item["контекст_кадра"] = _text(unit.get("что_делает"))
        lines.append(item)
    return {
        "номер_сцены": int(scene.get("номер") or 0),
        "сцена": _text(scene.get("сцена")),
        "место": _text(scene.get("место")),
        "событие": _text(scene.get("событие")),
        "персонажи": [
            {"код": _text(item.get("код")), "имя": _text(item.get("имя"))}
            for item in chars
            if isinstance(item, Mapping)
        ],
        "реплики": lines,
    }


def normalize_speech_reply(payload: Any) -> dict[int, dict[str, Any]]:
    """Ответ Диалогов → строки по ``порядок`` кадра."""
    raw = payload
    if isinstance(raw, Mapping):
        for key in ("реплики", "replicas", "dialogues"):
            if isinstance(raw.get(key), Sequence) and not isinstance(raw.get(key), (str, bytes)):
                raw = raw.get(key)
                break
        else:
            if isinstance(raw.get("сцена"), Mapping):
                return normalize_speech_reply(raw.get("сцена"))
            raw = []
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return {}
    out: dict[int, dict[str, Any]] = {}
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        try:
            order = int(_first(item.get("порядок"), item.get("order"), item.get("id")) or 0)
        except (TypeError, ValueError):
            continue
        if order <= 0:
            continue
        out[order] = {
            "текст": _text(_first(item.get("текст"), item.get("text"))),
            "эмоция": _text(_first(item.get("эмоция"), item.get("emotion"))),
            "кто": _text(_first(item.get("кто"), item.get("speaker"))),
        }
    return out


def build_scene_speech(
    scene: Mapping[str, Any],
    llm_lines: Mapping[int, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Собрать ``речь`` сцены; готовый текст не меняется, эмоции/задачи — от LLM."""
    units = speech_units(scene)
    if not units:
        return {"тип": "нет", "реплики": []}
    lines: list[dict[str, str]] = []
    for unit in units:
        speech = unit["слова"]
        order = int(unit.get("порядок") or 0)
        mode = _text(speech.get("режим")) or "готово"
        who = _text(speech.get("кто"))
        if not who:
            raise ValueError(f"сцена {scene.get('номер')}: реплика #{order} без кода говорящего")
        if not _CHAR_CODE_RE.match(who):
            raise ValueError(
                f"сцена {scene.get('номер')}: реплика #{order}: говорящий {who!r} не код cNN"
            )
        from_llm = (llm_lines or {}).get(order, {}) or {}
        emotion = _text(speech.get("эмоция")) or _text(from_llm.get("эмоция"))
        if mode == "готово":
            text = clean_spoken_text(speech.get("текст"))
            if not text:
                raise ValueError(
                    f"сцена {scene.get('номер')}: реплика #{order} помечена «готово», но слов нет"
                )
        else:
            text = clean_spoken_text(from_llm.get("текст"))
            if not text:
                raise ValueError(
                    f"сцена {scene.get('номер')}: для задачи реплики #{order} модель не дала текста "
                    f"(задача: {_text(speech.get('задача')) or '—'})"
                )
        lines.append({"кто": who, "текст": text, "эмоция": emotion})

    speakers = {line["кто"] for line in lines}
    if len(lines) > 1 and len(speakers) == 1:
        # Монолог из нескольких кадров: одна реплика, слова склеиваются.
        merged = " ".join(line["текст"] for line in lines)
        lines = [{"кто": lines[0]["кто"], "текст": merged, "эмоция": lines[0]["эмоция"]}]
    if len(lines) == 1:
        kind = "монолог"
    elif len(lines) >= 2 and len(speakers) >= 2:
        kind = "диалог"
    else:
        raise ValueError(
            f"сцена {scene.get('номер')}: не удалось собрать речь: "
            f"реплик {len(lines)}, говорящих {len(speakers)}"
        )
    return {"тип": kind, "реплики": lines}


# ── Батчи по сценам ──────────────────────────────────────────────────────────

#: Заголовок сцены: «СЦЕНА 1. ПРИЗЫВ», «Сцена 1: …», «## Scene 2», «Эпизод №3».
_SCENE_HEADING_RE = re.compile(
    r"(?im)^[ \t]*(?:#{1,3}[ \t]*)?(?:\*\*)?[ \t]*"
    r"(?:сцена|сценка|scene|эпизод|episode)[ \t]*[№#]?[ \t]*(\d+)[^\n]*$"
)
#: Альтернативные заголовки без номера: «INT. КОРИДОР», «ЭКСТ. ПЛОЩАДЬ».
_ALT_HEADING_RE = re.compile(
    r"(?im)^[ \t]*(?:#{1,3}[ \t]*)?(?:\*\*)?[ \t]*"
    r"(?:инт|экст|интерьер|экстерьер|int|ext)\.[ \t]*[^\n]+$"
)


def _clean_heading(line: str) -> str:
    text = re.sub(r"^[#*\s]+|[#*\s]+$", "", _text(line))
    return text[:120]


def _split_paragraphs(text: str, max_chars: int) -> list[str]:
    """Абзацы → части не длиннее ``max_chars`` (если абзац длиннее — режем)."""
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]
    parts: list[str] = []
    current: list[str] = []
    size = 0
    for paragraph in paragraphs:
        while len(paragraph) > max_chars:
            cut = paragraph.rfind(" ", 0, max_chars)
            if cut < max_chars // 2:
                cut = max_chars
            piece, paragraph = paragraph[:cut].strip(), paragraph[cut:].strip()
            if piece:
                parts.append(piece)
        if current and size + len(paragraph) + 2 > max_chars:
            parts.append("\n\n".join(current))
            current = []
            size = 0
        current.append(paragraph)
        size += len(paragraph) + 2
    if current:
        parts.append("\n\n".join(current))
    return [part for part in parts if part.strip()]


def split_scenario_batches(
    source_text: str, *, max_chars: int = 6000
) -> dict[str, Any]:
    """Разбить сценарий на батчи по сценам.

    Возвращает ``{"режим": "scenes"|"parts", "preface": "…", "batches": [...]}``.
    ``preface`` — текст до первой сцены (персонажи, география): он идёт в каждый
    батч как справочный контекст, а не как отдельная сцена.

    * Есть заголовки сцен — один батч = одна сцена (заголовок + её текст);
      нумерация сохраняется в ``label``.
    * Заголовков нет — абзацы группируются в части до ``max_chars``; модель
      сама делит часть на сцены, приёмщик перенумерует их по порядку.
    """
    source = _text(source_text)
    batches: list[dict[str, Any]] = []
    if not source:
        return {"режим": "scenes", "preface": "", "batches": batches}

    matches = list(_SCENE_HEADING_RE.finditer(source))
    if not matches:
        alt = list(_ALT_HEADING_RE.finditer(source))
        if alt:
            matches = alt
    if matches:
        preface = source[: matches[0].start()].strip()
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(source)
            text = source[match.start() : end].strip()
            if not text:
                continue
            heading = _clean_heading(match.group(0))
            number = match.group(1) if match.lastindex else ""
            label = f"сцена {number} · {heading}" if number else heading
            batches.append(
                {
                    "index": len(batches) + 1,
                    "label": label,
                    "text": text,
                    "сцена": int(number) if str(number).isdigit() else None,
                    "heading": heading,
                    "знаков": len(text),
                }
            )
        if batches:
            return {
                "режим": "scenes",
                "preface": preface,
                "batches": batches,
                "всего_знаков": len(source),
            }

    parts = _split_paragraphs(source, max_chars)
    for index, text in enumerate(parts, 1):
        batches.append(
            {
                "index": index,
                "label": f"часть {index} из {len(parts)}",
                "text": text,
                "сцена": None,
                "heading": "",
                "знаков": len(text),
            }
        )
    return {
        "режим": "parts",
        "preface": "",
        "batches": batches,
        "всего_знаков": len(source),
    }


# ── Сведение батчей ─────────────────────────────────────────────────────────


def _map_value(value: Any, mapping: dict[str, str]) -> str:
    raw = _text(value)
    return mapping.get(raw, raw) if raw else ""


def _batch_maps(payload: Mapping[str, Any]) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """Локальные коды батча → имена: персонажи, предметы, места.

    Коды назначаются моделью внутри каждого батча заново (c01…); после
    сведения они переводятся в имена, а глобальные коды назначает приёмщик.
    """
    char_map: dict[str, str] = {}
    item_map: dict[str, str] = {}
    place_map: dict[str, str] = {}
    scenes = _as_scenes(payload)

    def _scan_need(need: Any) -> None:
        if not isinstance(need, Mapping):
            return
        for kind, mapping, name_keys in (
            ("персонажи", char_map, ("имя", "name", "кто")),
            ("предметы", item_map, ("название", "name")),
            ("места", place_map, ("название", "name")),
        ):
            rows = need.get(kind)
            if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
                continue
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                code = _text(_first(row.get("код"), row.get("code")))
                name = _text(_first(*(row.get(key) for key in name_keys)))
                if not code or not name:
                    continue
                if kind == "персонажи" and name.startswith(("c0", "p0", "loc_")):
                    # Это не имя, а код, продублированный в поле имени.
                    continue
                mapping.setdefault(code, name)

    _scan_need(payload.get("нужно"))
    for scene in scenes:
        _scan_need(scene.get("нужно"))
        loc_code = _text(_first(scene.get("код_локации"), scene.get("location_id")))
        place = _text(_first(scene.get("место"), scene.get("location")))
        if loc_code and place:
            place_map.setdefault(loc_code, place)
        units = scene.get("единицы")
        if not isinstance(units, Sequence) or isinstance(units, (str, bytes)):
            continue
        for unit in units:
            if not isinstance(unit, Mapping):
                continue
            raw_speech = unit.get("слова")
            speech: Mapping[str, Any] = raw_speech if isinstance(raw_speech, Mapping) else {}
            actor_name = _text(_first(unit.get("кто"), unit.get("actor")))
            actor_code = _text(_first(unit.get("кто_код"), unit.get("actor_code")))
            if actor_code and actor_name and not _CHAR_CODE_RE.match(actor_name):
                char_map.setdefault(actor_code, actor_name)
            speech_code = _text(_first(speech.get("кто"), speech.get("speaker")))
            speech_name = actor_name
            if speech_code and speech_name and not _CHAR_CODE_RE.match(speech_name):
                char_map.setdefault(speech_code, speech_name)
            to_code = _text(_first(speech.get("кому"), speech.get("to")))
            if to_code and to_code in char_map:
                pass
            raw_items = unit.get("предметы")
            if isinstance(raw_items, Sequence) and not isinstance(raw_items, (str, bytes)):
                for raw_item in raw_items:
                    if isinstance(raw_item, Mapping):
                        item_code = _text(_first(raw_item.get("код"), raw_item.get("code")))
                        item_name = _text(_first(raw_item.get("название"), raw_item.get("name")))
                        if item_code and item_name:
                            item_map.setdefault(item_code, item_name)
    return char_map, item_map, place_map


def _convert_batch_scene(
    scene: Mapping[str, Any],
    char_map: dict[str, str],
    item_map: dict[str, str],
    place_map: dict[str, str],
) -> dict[str, Any]:
    """Сцена батча: коды → имена, задачи — пустые (приёмщик достроит канон)."""
    out = dict(scene)
    place = _text(_first(out.get("место"), out.get("location")))
    loc_code = _text(_first(out.get("код_локации"), out.get("location_id")))
    if loc_code and place_map.get(loc_code):
        place = place or place_map[loc_code]
    if place:
        out["место"] = place
    # Корневой код сохраняем как есть (промт требует один канонический
    # loc_-код на физическое место во всех сценах). Если модель код не дала,
    # приёмщик выведет loc_<slug> из «место»; одинаковый slug в батчах сведётся.
    out["код_локации"] = loc_code or place
    if not _text(out.get("сцена")):
        out["сцена"] = _text(out.get("событие")) or place

    raw_need = out.get("нужно")
    need_in: Mapping[str, Any] = raw_need if isinstance(raw_need, Mapping) else {}
    need: dict[str, Any] = {}
    chars: list[dict[str, Any]] = []
    for row in need_in.get("персонажи") or []:
        if not isinstance(row, Mapping):
            continue
        item = dict(row)
        code = _text(_first(item.get("код"), item.get("code")))
        name = _text(_first(item.get("имя"), item.get("name"), item.get("кто"))) or char_map.get(code, "")
        if not name:
            continue
        item["имя"] = name
        item["код"] = name
        raw_parent = _text(
            _first(item.get("родитель"), item.get("parent"), item.get("основа"))
        )
        if raw_parent:
            item["родитель"] = _map_value(raw_parent, char_map)
        chars.append(item)
    need["персонажи"] = chars

    items: list[dict[str, Any]] = []
    for row in need_in.get("предметы") or []:
        if not isinstance(row, Mapping):
            continue
        item = dict(row)
        code = _text(_first(item.get("код"), item.get("code")))
        name = _text(_first(item.get("название"), item.get("name"))) or item_map.get(code, "")
        if not name:
            continue
        item["название"] = name
        item["код"] = name
        items.append(item)
    need["предметы"] = items

    places: list[dict[str, Any]] = []
    for row in need_in.get("места") or []:
        if not isinstance(row, Mapping):
            continue
        item = dict(row)
        code = _text(_first(item.get("код"), item.get("code")))
        name = _text(_first(item.get("название"), item.get("name"))) or place_map.get(code, "") or place
        if not name:
            continue
        item["название"] = name
        # Код корня — канонический loc_-код сцены; имя места (человеческое)
        # остаётся в «название». Зоны/старые коды валидатор отсекает ещё до
        # сведения; здесь всё, что относится к корню, получает его код.
        if loc_code and (code in (loc_code, place) or name == place or code in place_map):
            item["код"] = loc_code
        else:
            item["код"] = name
        item.setdefault("режим", "частично")
        places.append(item)
    if not places and place:
        places.append(
            {
                "название": place,
                "код": loc_code or place,
                "режим": "частично",
                "задача": "достроить паспорт места: стены, входы, окна, мебель, стороны света",
            }
        )
    need["места"] = places
    need["проёмы"] = list(need_in.get("проёмы") or []) if isinstance(need_in.get("проёмы"), list) else []
    out["нужно"] = need

    out["персонажи"] = list(
        dict.fromkeys(
            _map_value(value, char_map)
            for value in (out.get("персонажи") or [])
            if _map_value(value, char_map)
        )
    )
    out["предметы"] = list(
        dict.fromkeys(
            _map_value(value, item_map)
            for value in (out.get("предметы") or [])
            if _map_value(value, item_map)
        )
    )

    units: list[dict[str, Any]] = []
    raw_units = out.get("единицы")
    if isinstance(raw_units, Sequence) and not isinstance(raw_units, (str, bytes)):
        for raw_unit in raw_units:
            if not isinstance(raw_unit, Mapping):
                continue
            unit = dict(raw_unit)
            actor_raw = _text(_first(unit.get("кто"), unit.get("кто_код")))
            actor = _map_value(actor_raw, char_map) if actor_raw else ""
            if actor:
                unit["кто"] = actor
            if "кто_код" in unit:
                unit["кто_код"] = actor
            raw_fc = _text(unit.get("фон_код"))
            if raw_fc:
                unit["фон_код"] = (
                    (loc_code or place)
                    if (raw_fc in (loc_code, place) or place_map.get(raw_fc) == place)
                    else _map_value(raw_fc, place_map)
                )
            speech = unit.get("слова")
            if isinstance(speech, Mapping):
                speech = dict(speech)
                for key in ("кто", "кому"):
                    if key in speech:
                        speech[key] = _map_value(speech.get(key), char_map)
                unit["слова"] = speech
            raw_items = unit.get("предметы")
            mapped_items: list[str] = []
            if isinstance(raw_items, Sequence) and not isinstance(raw_items, (str, bytes)):
                for raw_item in raw_items:
                    if isinstance(raw_item, Mapping):
                        item_code = _text(_first(raw_item.get("код"), raw_item.get("code")))
                        item_name = _text(_first(raw_item.get("название"), raw_item.get("name")))
                        value = item_name or item_map.get(item_code, item_code)
                    else:
                        value = _map_value(raw_item, item_map)
                    if value and value.casefold() not in {v.casefold() for v in mapped_items}:
                        mapped_items.append(value)
            unit["предметы"] = mapped_items
            units.append(unit)
    out["единицы"] = units
    # Задачи пересоберёт приёмщик: id sN-… должны соответствовать новой
    # нумерации сцен, а не локальному номеру батча.
    out["задачи"] = []
    return out


_CLONE_RE = re.compile(r"(?i)\b(клон|клоны|копия|копии|двойник|двойники|дубликат|дубликаты)\b")
#: Признаки части локации / персонажа / способности / крупного объекта среды.
#: Такие вещи не могут быть самостоятельным предметом (правила 1–3 items_lf).
_NON_ITEM_RE = re.compile(
    r"(?i)(?:стен[аыу]|фасад|колонн|портик|башн|труб[аыу]|креплен|огражд|бордюр|"
    r"урн[аыу]|экран|эстакад|опор[аыу]|плит[аыу]|облом|панел|машин|седан|автобус|"
    r"велосипед|доспех|брон(?:я|и|ю)|одежд|волос|прядь|глинян|тело|сусаноо|"
    r"святилищ|территор|контур|круг|небоскр|мостов|улиц|перекр[её]ст|площад|"
    r"тротуар|фонар|светофор|вывеск|автомобил|транспорт|каменн)"
)


def _collective_parts_in(name: str, known: set[str]) -> list[str]:
    parts = [part.strip() for part in re.split(r"\s+и\s+|[;,]", name or "") if part.strip()]
    if len(parts) >= 2 and all(part.casefold() in known for part in parts):
        return parts
    return []


def _non_item_reason(name: str) -> str:
    m = _NON_ITEM_RE.search(name or "")
    if not m:
        return ""
    return f"«{m.group(0)}» — часть локации/персонажа/способности, не предмет"


def batch_payload_problems(payload: Mapping[str, Any]) -> list[str]:
    """Проверить ответ батча до сведения.

    Ловит: коллективных персонажей, клонов/копий, детей без родителя,
    неизвестных актёров/предметы в кадрах, предметы-части локаций/персонажей,
    лишние/старые локации и фон_код не корня сцены. Обработчик повторяет
    батч один раз; молчаливые auto-add в normalize больше не спасают.
    """
    if not isinstance(payload, Mapping):
        return ["ответ батча — не объект"]
    scenes = _as_scenes(payload)
    if not scenes:
        return ["в ответе батча нет сцен"]
    problems: list[str] = []

    # Все персонажи батча — чтобы дочерний мог ссылаться на основу из другой сцены.
    all_char_rows: list[tuple[Any, Mapping[str, Any]]] = []
    for scene in scenes:
        raw_need0 = scene.get("нужно")
        need0: Mapping[str, Any] = raw_need0 if isinstance(raw_need0, Mapping) else {}
        for row in need0.get("персонажи") or []:
            if isinstance(row, Mapping):
                all_char_rows.append((scene.get("номер") or "?", row))
    all_char_names = {
        _text(row.get("имя") or row.get("name")).casefold()
        for _, row in all_char_rows
        if _text(row.get("имя") or row.get("name"))
    }
    all_char_codes = {
        _text(_first(row.get("код"), row.get("code"))).casefold()
        for _, row in all_char_rows
        if _text(_first(row.get("код"), row.get("code")))
    }
    parent_by_row: dict[int, str] = {}
    for idx, (_no, row) in enumerate(all_char_rows):
        raw_parent = _text(_first(row.get("родитель"), row.get("parent"), row.get("основа")))
        if not raw_parent:
            continue
        p = raw_parent.casefold()
        if p not in all_char_names and p not in all_char_codes:
            problems.append(
                f"персонаж {_text(row.get('имя') or row.get('name'))}: родитель {raw_parent!r} не заявлен"
            )
            continue
        if p == _text(row.get("имя") or row.get("name")).casefold() or p == _text(
            _first(row.get("код"), row.get("code"))
        ).casefold():
            problems.append(
                f"персонаж {_text(row.get('имя') or row.get('name'))}: родитель указывает на себя"
            )
            continue
        for pidx, (_pno, prow) in enumerate(all_char_rows):
            if pidx == idx:
                continue
            if p in {
                _text(prow.get("имя") or prow.get("name")).casefold(),
                _text(_first(prow.get("код"), prow.get("code"))).casefold(),
            }:
                if _text(_first(prow.get("родитель"), prow.get("parent"), prow.get("основа"))):
                    problems.append(
                        f"персонаж {_text(row.get('имя') or row.get('name'))}: родитель "
                        f"{raw_parent!r} сам является дочерним — основа должна быть базовой"
                    )
                parent_by_row[idx] = raw_parent
                break
        if not _text(
            _first(row.get("что_изменилось"), row.get("изменение"), row.get("признак"))
        ):
            problems.append(
                f"дочерний персонаж {_text(row.get('имя') or row.get('name'))}: "
                "не указано «что_изменилось»"
            )

    for scene in scenes:
        no = scene.get("номер") or "?"
        raw_need = scene.get("нужно")
        need: Mapping[str, Any] = raw_need if isinstance(raw_need, Mapping) else {}
        char_rows = [row for row in (need.get("персонажи") or []) if isinstance(row, Mapping)]
        scene_char_names = {
            _text(row.get("имя") or row.get("name")).casefold()
            for row in char_rows
            if _text(row.get("имя") or row.get("name"))
        }
        scene_char_codes = {
            _text(_first(row.get("код"), row.get("code"))).casefold()
            for row in char_rows
            if _text(_first(row.get("код"), row.get("code")))
        }
        seen_char_names: set[str] = set()
        for row in char_rows:
            name = _text(row.get("имя") or row.get("name"))
            code = _text(_first(row.get("код"), row.get("code")))
            role = _text(_first(row.get("роль"), row.get("role")))
            if not name or _CHAR_CODE_RE.match(name):
                problems.append(f"сцена {no}: персонаж без имени ({name or '—'})")
                continue
            key = name.casefold()
            if key in seen_char_names:
                problems.append(f"сцена {no}: персонаж {name!r} объявлен дважды")
            seen_char_names.add(key)
            parts = _collective_parts_in(name, all_char_names | scene_char_names)
            if parts:
                problems.append(f"сцена {no}: коллективный персонаж {name!r} вместо отдельных кодов")
            if _CLONE_RE.search(name) or _CLONE_RE.search(role) or _CLONE_RE.search(name + " " + role):
                problems.append(
                    f"сцена {no}: {name!r} — клон/копия; не записывай его персонажем, "
                    "используй код основы в кадрах"
                )
            if not code:
                problems.append(f"сцена {no}: персонаж {name!r} без кода")
        # Актёры в кадрах — только заявленные в этой сцене, без клонов/коллективов.
        for unit in scene.get("единицы") or []:
            if not isinstance(unit, Mapping):
                continue
            raw_speech = unit.get("слова")
            speech: Mapping[str, Any] = raw_speech if isinstance(raw_speech, Mapping) else {}
            for label, raw in (
                ("кто", _first(unit.get("кто"), unit.get("кто_код"))),
                ("реплика.кто", speech.get("кто")),
                ("реплика.кому", speech.get("кому")),
            ):
                val = _text(raw)
                if not val or val.casefold() in ("всем", "толпе", "зрителю", "публике"):
                    continue
                if _CLONE_RE.search(val) or _collective_parts_in(val, all_char_names):
                    problems.append(
                        f"сцена {no}, кадр {unit.get('порядок')}: {label}={val!r} — "
                        "клон/копия/коллектив вместо кода персонажа"
                    )
                    continue
                if label == "реплика.кому" and val.casefold() not in (scene_char_names | scene_char_codes):
                    # Адресат может быть заявлен в другой сцене батча — это не ошибка.
                    if val.casefold() not in (all_char_names | all_char_codes):
                        problems.append(
                            f"сцена {no}, кадр {unit.get('порядок')}: адресат {val!r} не заявлен"
                        )
                    continue
                if val.casefold() not in (scene_char_names | scene_char_codes):
                    problems.append(
                        f"сцена {no}, кадр {unit.get('порядок')}: {label}={val!r} не заявлен "
                        "в нужно.персонажи этой сцены"
                    )

        scene_codes = {
            _text(v).casefold()
            for v in (scene.get("персонажи") or [])
            if _text(v)
        }
        for value in scene_codes:
            if value not in scene_char_codes and value not in scene_char_names:
                problems.append(f"сцена {no}: в «персонажи» указан незаявленный {value!r}")

        declared_item_codes: set[str] = set()
        declared_item_names: set[str] = set()
        for row in need.get("предметы") or []:
            if not isinstance(row, Mapping):
                continue
            name = _text(row.get("название") or row.get("name"))
            code = _text(_first(row.get("код"), row.get("code")))
            if not name or _ITEM_CODE_RE.match(name):
                problems.append(f"сцена {no}: предмет без названия ({name or '—'})")
                continue
            rule = _non_item_reason(name)
            if rule:
                problems.append(f"сцена {no}: предмет {name!r} отклонён — {rule}")
            if code:
                declared_item_codes.add(code)
            declared_item_names.add(name.casefold())
        if len(declared_item_names) != len(
            {_text(row.get("название") or row.get("name")).casefold()
             for row in (need.get("предметы") or [])
             if isinstance(row, Mapping) and _text(row.get("название") or row.get("name"))}
        ):
            problems.append(f"сцена {no}: дубли предметов в нужно.предметы")

        for raw in scene.get("предметы") or []:
            val = _text(raw)
            if not val:
                continue
            if _ITEM_CODE_RE.match(val):
                if val not in declared_item_codes:
                    problems.append(f"сцена {no}: предмет {val!r} не заявлен в нужно.предметы")
            elif val.casefold() not in declared_item_names:
                problems.append(
                    f"сцена {no}: предмет {val!r} не заявлен в нужно.предметы "
                    "(в кадре/сцене нельзя упоминать незаявленный предмет)"
                )

        for unit in scene.get("единицы") or []:
            if not isinstance(unit, Mapping):
                continue
            for raw in unit.get("предметы") or []:
                if isinstance(raw, Mapping):
                    code = _text(_first(raw.get("код"), raw.get("code")))
                    name = _text(_first(raw.get("название"), raw.get("name")))
                else:
                    code = _text(raw) if _ITEM_CODE_RE.match(_text(raw)) else ""
                    name = "" if code else _text(raw)
                if not code and not name:
                    continue
                ok = (code and code in declared_item_codes) or (
                    name and name.casefold() in declared_item_names
                )
                if not ok:
                    problems.append(
                        f"сцена {no}, кадр {unit.get('порядок')}: предмет "
                        f"{name or code!r} не заявлен в нужно.предметы"
                    )

        # Локации: одна корневая локация на сцену, фон_код = корень.
        root_raw = _text(_first(scene.get("код_локации"), scene.get("location_id")))
        root = location_code(root_raw)
        if not root:
            problems.append(f"сцена {no}: нет корректного кода_локации")
        place_names: set[str] = set()
        root_declared = False
        for row in need.get("места") or []:
            if not isinstance(row, Mapping):
                continue
            name = _text(row.get("название") or row.get("name"))
            ecode = location_code(_first(row.get("код"), row.get("code")), fallback=root)
            if not name or name.startswith("loc_"):
                problems.append(f"сцена {no}: место без названия ({name or '—'})")
                continue
            if root and ecode != root:
                problems.append(
                    f"сцена {no}: лишняя локация/зона {name!r} ({ecode}) — "
                    f"у сцены один корень {root}; зоны описывай в обстановке/паспорте"
                )
            else:
                root_declared = True
            if root and ecode == root:
                place_names.add(name.casefold())
        if root and not root_declared:
            problems.append(f"сцена {no}: корневая локация {root} не заявлена в нужно.места")
        if scene.get("дочерние_фоны"):
            problems.append(
                f"сцена {no}: дочерние_фоны не используются — одна корневая локация на сцену, "
                "зоны описываются внутри неё"
            )
        for unit in scene.get("единицы") or []:
            fc = _text(unit.get("фон_код"))
            if fc and root and location_code(fc) != root:
                problems.append(
                    f"сцена {no}, кадр {unit.get('порядок')}: фон_код {fc!r} не корень сцены {root}"
                )

        # Смешивание: один и тот же объект не может быть и персонажем, и предметом/локацией.
        for item_name in declared_item_names:
            if item_name in scene_char_names:
                problems.append(f"сцена {no}: {item_name!r} одновременно персонаж и предмет")
            if item_name in place_names:
                problems.append(f"сцена {no}: {item_name!r} одновременно локация и предмет")

    return list(dict.fromkeys(problems))


def merge_intake_batches(batch_payloads: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Свести ответы батчей в один список сцен с именами вместо локальных кодов."""
    merged: list[dict[str, Any]] = []
    for payload in batch_payloads:
        if not isinstance(payload, Mapping):
            raise ValueError("логика-приём: ответ батча — не JSON-объект")
        scenes = _as_scenes(payload)
        if not scenes:
            raise ValueError("логика-приём: в ответе батча нет сцен")
        char_map, item_map, place_map = _batch_maps(payload)
        for scene in scenes:
            merged.append(_convert_batch_scene(scene, char_map, item_map, place_map))
    if not merged:
        raise ValueError("логика-приём: после сведения батчей не осталось сцен")
    # Сквозная нумерация: в каждом батче модель нумеровала сцены с 1.
    for index, scene in enumerate(merged, 1):
        scene["номер"] = index
    return merged


__all__ = [
    "INTAKE_VERSION",
    "UNIT_TYPES",
    "NEED_MODES",
    "clean_spoken_text",
    "location_code",
    "normalize_intake",
    "normalize_speech_reply",
    "split_scenario_batches",
    "batch_payload_problems",
    "merge_intake_batches",
    "speech_needs_llm",
    "speech_prompt_payload",
    "speech_units",
    "build_scene_speech",
    "chars_need_book",
]
