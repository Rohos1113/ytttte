"""Pure per-shot cinematography validation; no directing or geometry judgement.

A filming block accompanies Shots and uses independent start/end framing. This
module never rewrites a shot, calls a model, or reads/publishes project state.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from app.services.plan_cinema.staging_lock import present_codes

SIZES = frozenset({"дальний", "общий", "средний до колен", "средний до пояса", "средне-крупный", "крупный", "деталь"})
HORIZONTAL = frozenset({"спереди", "спереди слева три четверти", "спереди справа три четверти", "левый профиль", "правый профиль", "сзади слева три четверти", "сзади справа три четверти", "со спины", "не применяется"})
VERTICAL = frozenset({"на уровне объекта", "сверху под углом", "строго сверху", "снизу под углом"})
SHOW = frozenset({"прямой обзор", "через левое плечо", "через правое плечо", "от лица"})
#: Новый строковый ракурс промта «Шоты»: только высота камеры, без трёх осей.
ANGLES = frozenset({"сверху", "снизу", "на уровне глаз", "нижний, от земли"})
TRANSITIONS = frozenset({"склейка", "продолжение композиции", "непрерывный переход", "конец сцены"})
_FILMING = {"задача", "начало", "конец", "движение", "стык"}
_ENDPOINT = {"план", "ракурс", "точка", "высота", "направление", "фокус", "видимые"}
# Новый контракт промта «Шоты»: панель локации для каждого endpoint. Поле
# необязательно для старых карточек, но, если присутствует, должно быть
# одним из двух значений; иначе батч целиком уходит в отказ.
_OPTIONAL_ENDPOINT = {"панель_локации"}
_PANELS = frozenset({"верхнее", "нижнее"})
_VISIBLE = {"код", "часть_тела", "место_в_изображении"}
_ANGLE = {"горизонтальный": HORIZONTAL, "вертикальный": VERTICAL, "показ": SHOW}
_CODE = re.compile(r"c\d{2,}\Z")
_VARIATION = re.compile(r"\bвариация\s+(c\d{2,})\b", re.IGNORECASE)
_BASE_FIELDS = ("base", "base_id", "base_code", "variant_of", "parent_id")


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _identities(registry: Sequence[Mapping[str, Any]]) -> tuple[dict[str, str], list[str]]:
    """Map known aliases to physical people; do not guess from shared forenames."""
    people: dict[str, Mapping[str, Any]] = {}
    issues: list[str] = []
    for person in registry:
        if not isinstance(person, Mapping):
            issues.append("Съёмка: запись реестра должна быть объектом")
            continue
        code = person.get("id")
        if not isinstance(code, str) or not _CODE.fullmatch(code):
            issues.append("Съёмка: реестр требует id персонажа cNN")
            continue
        if code in people:
            issues.append(f"Съёмка: повтор кода реестра {code}")
        people[code] = person
    parents: dict[str, str] = {}
    for code, person in people.items():
        candidates = set(_VARIATION.findall(str(person.get("имя") or person.get("name") or "").lower()))
        candidates.update(person[field] for field in _BASE_FIELDS if isinstance(person.get(field), str) and _CODE.fullmatch(person[field]))
        candidates.discard(code)
        if len(candidates) > 1:
            issues.append(f"Съёмка: неоднозначная базовая личность {code}")
            parents[code] = code
        else:
            parents[code] = next(iter(candidates), code)
    canonical: dict[str, str] = {}
    for code in people:
        seen: set[str] = set()
        current = code
        while parents.get(current, current) != current:
            if current in seen:
                issues.append(f"Съёмка: цикл вариантов {code}")
                break
            seen.add(current)
            current = parents[current]
            if current not in people:
                issues.append(f"Съёмка: неизвестная база {current} для {code}")
                break
        canonical[code] = current if current in people and current not in seen else code
    return canonical, issues


def filming_problems(
    shots: Sequence[Any], registry: Sequence[Mapping[str, Any]] = (), *, require_mode: bool = False,
    validate_character_codes: bool = True,
) -> list[str]:
    """Check required shape, explicit endpoint choices, links and physical cast.

    With validate_character_codes=False, visible codes need only be strings;
    registry identity, code syntax and physical-person duplicate checks are skipped.
    Empty visible lists support object/space inserts; several faces in a close-up
    are valid. With no registry, code syntax/duplicates are checked but physical
    presence cannot be certified. With registry, aliases share one body; this
    does not prove that a declared outfit is the active appearance at that time.
    END additionally accepts cast present at the immediate next shot's START:
    this boundary heuristic permits entries, but does not prove their timing or
    causality. START never borrows future cast; the final END has no such hint.
    The function deliberately does not certify perspective, occlusion, focus,
    camera route safety, facial emotion, screenplay entailment, or artistic merit.
    """
    if not isinstance(shots, Sequence) or isinstance(shots, (str, bytes)):
        return ["Съёмка: нужен список шотов"]
    if not shots:
        return ["Съёмка: список шотов пуст"]
    canonical, problems = _identities(registry) if validate_character_codes else ({}, [])
    ids: list[Any] = [shot.get("id") if isinstance(shot, Mapping) else None for shot in shots]
    valid_ids = [ident for ident in ids if _text(ident)]
    if len(valid_ids) != len(ids) or len(set(valid_ids)) != len(valid_ids):
        problems.append("Съёмка: id шотов должны быть непустыми уникальными строками")
    for index, shot in enumerate(shots):
        label = str(ids[index]) if _text(ids[index]) else f"Шот {index + 1}"
        if not isinstance(shot, Mapping):
            problems.append(f"{label}: шот должен быть объектом")
            continue
        block = shot.get("съемка")
        if not isinstance(block, Mapping):
            problems.append(f"{label}: съемка должна быть объектом")
            continue
        mode = block.get("точность")
        single = mode == "одна картинка"
        required = _FILMING - {"конец"} if single else _FILMING
        allowed = required | {"точность"}
        if not single:
            allowed |= {"изменения", "причина_пары"}
        if not required.issubset(block) or set(block) - allowed:
            problems.append(f"{label}: неверные поля съемки для режима {mode or 'legacy'}")
            continue
        if (require_mode or "точность" in block) and mode not in ("одна картинка", "старт/конец"):
            problems.append(f"{label}: съемка.точность — одна картинка или старт/конец")
        if mode == "старт/конец":
            if not _text(block.get("причина_пары")):
                problems.append(f"{label}: причина_пары должна объяснять, какое важное начало уже не будет видно в середине/конце")
            if "изменения" not in block:
                problems.append(f"{label}: пара требует съемка.изменения")
        for field in ("задача", "движение"):
            if not _text(block[field]):
                problems.append(f"{label}: съемка.{field} должна быть непустой строкой")
        allowed = {canonical.get(code, code) for code in present_codes(shot, registry)} if validate_character_codes and registry else set()
        end_allowed = set(allowed)
        if validate_character_codes and registry and index + 1 < len(shots) and isinstance(shots[index + 1], Mapping):
            end_allowed.update(canonical.get(code, code) for code in present_codes(shots[index + 1], registry))
        for state in (("начало",) if single else ("начало", "конец")):
            endpoint = block[state]
            prefix = f"{label} съемка.{state}"
            if (not isinstance(endpoint, Mapping)
                    or not _ENDPOINT.issubset(endpoint)
                    or set(endpoint) - (_ENDPOINT | _OPTIONAL_ENDPOINT)):
                problems.append(f"{prefix}: неверные поля endpoint")
                continue
            plan = endpoint["план"]
            if not isinstance(plan, str) or plan not in SIZES:
                problems.append(f"{prefix}: неизвестный план")
            for field in ("точка", "высота", "направление", "фокус"):
                if not _text(endpoint[field]):
                    problems.append(f"{prefix}.{field}: нужна непустая строка")
            if "панель_локации" in endpoint:
                panel = endpoint["панель_локации"]
                if not isinstance(panel, str) or panel not in _PANELS:
                    problems.append(f"{prefix}.панель_локации: только «верхнее» или «нижнее»")
            angle = endpoint["ракурс"]
            if isinstance(angle, str):
                if angle not in ANGLES:
                    problems.append(f"{prefix}.ракурс: неизвестное значение")
            elif isinstance(angle, Mapping) and set(angle) == set(_ANGLE):
                for field, choices in _ANGLE.items():
                    value = angle[field]
                    if not isinstance(value, str) or value not in choices:
                        problems.append(f"{prefix}.ракурс.{field}: неизвестное значение")
            else:
                problems.append(
                    f"{prefix}: ракурс — строка из {sorted(ANGLES)} "
                    "или объект с горизонтальный, вертикальный и показ"
                )
            visible = endpoint["видимые"]
            if not isinstance(visible, list):
                problems.append(f"{prefix}: видимые должны быть списком")
                continue
            seen: set[str] = set()
            for item in visible:
                if not isinstance(item, Mapping) or set(item) != _VISIBLE:
                    problems.append(f"{prefix}: видимый требует код, часть_тела и место_в_изображении")
                    continue
                code = item["код"]
                if not isinstance(code, str):
                    problems.append(f"{prefix}: неверный код видимого персонажа")
                    continue
                if validate_character_codes and not _CODE.fullmatch(code):
                    problems.append(f"{prefix}: неверный код видимого персонажа")
                    continue
                if validate_character_codes:
                    body = canonical.get(code, code)
                    if body in seen:
                        problems.append(f"{prefix}: один физический персонаж {code} указан дважды")
                    seen.add(body)
                    if registry:
                        if code not in canonical:
                            problems.append(f"{prefix}: {code} нет в реестре")
                        elif body not in (allowed if state == "начало" else end_allowed):
                            problems.append(f"{prefix}: {code} физически отсутствует в кадре")

                for field in ("часть_тела", "место_в_изображении"):
                    if not _text(item[field]):
                        problems.append(f"{prefix}: {field} должна быть непустой строкой")
        if "изменения" in block:
            changes = block["изменения"]

            def _nonempty(value: Any) -> bool:
                if isinstance(value, str):
                    return bool(value.strip())
                if isinstance(value, Mapping):
                    return bool(value) and any(_nonempty(item) for item in value.values())
                if isinstance(value, (list, tuple)):
                    return bool(value) and any(_nonempty(item) for item in value)
                return value is not None

            if isinstance(changes, str):
                valid_changes = _nonempty(changes)
            elif isinstance(changes, Mapping):
                # Пустая карта допустима: пара может быть только из-за
                # появления/поворота, без изменения полей END.
                valid_changes = all(_nonempty(value) for value in changes.values())
            elif isinstance(changes, (list, tuple)):
                valid_changes = bool(changes) and any(_nonempty(value) for value in changes)
            else:
                valid_changes = False
            if not valid_changes:
                problems.append(f"{label}: съемка.изменения — нужны непустые изменения и причины")

        link = block["стык"]
        if not isinstance(link, Mapping) or set(link) != {"следующий", "тип", "причина"}:
            problems.append(f"{label}: стык требует следующий, тип и причина")
            continue
        kind = link["тип"]
        if not isinstance(kind, str) or kind not in TRANSITIONS:
            problems.append(f"{label}: неизвестный тип стыка")
        if not _text(link["причина"]):
            problems.append(f"{label}: нужна причина стыка")
        following = ids[index + 1] if index + 1 < len(ids) else None
        if link["следующий"] != following:
            problems.append(f"{label}: стык должен ссылаться на непосредственно следующий шот или null в конце")
        if index + 1 == len(ids):
            if kind != "конец сцены":
                problems.append(f"{label}: последний стык должен быть конец сцены")
        elif kind == "конец сцены":
            problems.append(f"{label}: конец сцены допустим только в последнем шоте")
    return problems
