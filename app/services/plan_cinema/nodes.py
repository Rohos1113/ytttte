"""Диспетчер нод группы ``plan_cinema`` (``pk_*``): «Кино по плану».

Группа подключена пользовательской JSON-спекой ``node_groups/plan_cinema.json``;
``app/services/node_groups.py`` и ``app/orchestrator/steps/enrich_xlsx.py`` не
правятся. Хук раннера — две точки входа этого модуля:

- ``is_plan_cinema_node(node_key)`` — «моя ли нода»;
- ``run_plan_cinema_node(session, project, node_key=..., slot_idx=...)`` — исполнить.

Обработчики читают входы и пишут результаты только через модули пакета:
``plan_cinema.source`` (режим plan и текст плана), ``plan_cinema.apply``
(БД и артефакты), ``plan_cinema.gates`` (гейты). Исходная механика проекта
только импортируется (промты, оператор GPT, отчёт, стиль) — без правок.

Модель зовётся только для нод с промт-вариантом; «Стиль» и «Отчёт» — код.
Ответ модели всегда забираем текстом и разбираем JSON сами: это одинаково
работает для artifact- и project_file-нод и не требует отдельного
apply-ops-моста раннера.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, NamedTuple

from app.services.plan_cinema import shot_inputs

logger = logging.getLogger(__name__)

GROUP_ID = "plan_cinema"

#: Ключ meta, включающий режим плана (CONTRACT.md §2).
SOURCE_MODE_KEY = "source_mode"
PLAN_MODE = "plan"

ARTIFACT_SCENES = "plan_scenes.json"
ARTIFACT_DIALOGUES = "dialogues.json"
ARTIFACT_SHOTS = "shots.json"
ARTIFACT_QC = "qc_report.json"
ARTIFACT_FIX = "shots_fix_report.json"
ARTIFACT_CHECK = "shots_check_report.json"
ARTIFACT_AUDIT = "shots_audit_report.json"
ARTIFACT_INTEGRITY = "scenario_integrity_report.json"
ARTIFACT_INTEGRITY_REPAIR = "scenario_integrity_repair.json"
ARTIFACT_INTEGRITY_TASKS = "scenario_integrity_tasks.json"
ARTIFACT_STYLE = "style_report.json"
ARTIFACT_REPORT = "report.json"
ARTIFACT_PROMPTS = "image_prompts_report.json"

#: Минимум сцен в артефакте «Сцены по плану» (CONTRACT.md §4: гейт R-PLAN-COVER).
MIN_SCENES = 1
#: Попыток ответа модели на гейт R-PLAN-COVER (CONTRACT.md §4: один повтор).
COVER_ATTEMPTS = 3
#: Порог карточки фона: локация должна встречаться в кадрах больше одного раза.
#: Одиночное место карточку не заводит — его описывает сам кадр (plan_backgrounds.md).
BACKGROUND_MIN_FRAMES = 2
#: Код фона (тот же контракт, что ``apply.SCENE_BACKGROUND_CODE_RE``).
_BACKGROUND_CODE_RE = re.compile(r"^f\d{2,}$")


# ── Реестр нод ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class PlanCinemaNodeSpec:
    """Описание одной ноды группы (совпадает с ``node_groups/plan_cinema.json``)."""
    kind: str
    local_key: str
    label: str
    prompt_variant: str | None
    output_mode: str

    @property
    def node_id(self) -> str:
        return f"n_excel_gpt_{self.local_key}"

    @property
    def suffix(self) -> str:
        return f"_{self.local_key}"

    @property
    def uses_model(self) -> bool:
        """Зовёт ли нода модель. «Стиль» и «Отчёт» — код, промт — имя файла."""
        return self.kind not in CODE_ONLY_KINDS


#: Ноды группы в порядке цепочки (CONTRACT.md §1).
NODE_SPECS: tuple[PlanCinemaNodeSpec, ...] = (
    # Приём сценария в произвольной форме: вход — project.topic (нода «0 · Сценарий»),
    # выход — scene_logic.json и Frame-сцены с attrs["логика_сцены"]. Не заменяет
    # старую цепочку pk_scenes → … → pk_logic: это отдельная стартовая группа.
    PlanCinemaNodeSpec("intake", "pk_intake", "Логика: приём и каркас", "logic_intake_v1", "project_file"),
    PlanCinemaNodeSpec("dialogues_lf", "pk_dialogues_lf", "Диалоги по логике", "dialogues_lf", "project_file"),
    # Приём сценария: ноды 3–8. 9 · Камера в эту группу не входит (решение
    # пользователя 21.12.2026); пространство/шоты/проверка переиспользуют
    # проверенные handlers P7, но под своими ключами и промтами.
    PlanCinemaNodeSpec("cast_lf", "pk_cast_lf", "Персонажи по логике", "cast_lf", "project_file"),
    PlanCinemaNodeSpec("items_lf", "pk_items_lf", "Предметы по логике", "items_lf", "project_file"),
    PlanCinemaNodeSpec("locations_lf", "pk_locations_lf", "Локации по логике", "locations_passport_ru", "artifact"),
    PlanCinemaNodeSpec("space_lf", "pk_space_lf", "Пространство по логике", "space_frames_plan_ru", "project_file"),
    PlanCinemaNodeSpec("shots_lf", "pk_shots_lf", "Шоты по логике", "scenes_to_frames_plan_units_ru", "project_file"),
    PlanCinemaNodeSpec("audit_lf", "pk_audit_lf", "Проверка шотов по логике", None, "artifact"),
    PlanCinemaNodeSpec(
        "logic_audit",
        "pk_logic_audit",
        "Проверка логики: персонажи, предметы, локации",
        None,
        "artifact",
    ),
    PlanCinemaNodeSpec("scenes", "pk_scenes", "Сцены по плану", "plan_to_scenes", "artifact"),
    PlanCinemaNodeSpec("cast", "pk_cast", "Персонажи", "plan_cast", "project_file"),
    PlanCinemaNodeSpec("items", "pk_items", "Предметы", "plan_items", "project_file"),
    PlanCinemaNodeSpec("skeleton", "pk_skeleton", "Каркас", "scene_skeleton_plan", "project_file"),
    PlanCinemaNodeSpec("dialogues", "pk_dialogues", "Диалоги", "plan_dialogues", "project_file"),
    PlanCinemaNodeSpec("locations", "pk_locations", "Локации", "locations_passport_ru", "artifact"),
    PlanCinemaNodeSpec(
        "light", "pk_light", "Свет и эффекты", "location_light_ru", "artifact"
    ),
    PlanCinemaNodeSpec("logic", "pk_logic", "Логика", "scene_logic_ru", "project_file"),
    PlanCinemaNodeSpec(
        "space", "pk_space", "Пространство", "space_frames_plan_ru", "project_file"
    ),
    PlanCinemaNodeSpec("shots", "pk_shots", "Шоты", "scenes_to_frames_plan_ru", "project_file"),
    PlanCinemaNodeSpec(
        "audit", "pk_audit", "Проверка Шотов", "shots_audit_units_ru", "artifact"
    ),
    PlanCinemaNodeSpec(
        "integrity",
        "pk_integrity",
        "Целостность сценария",
        "scenario_integrity_ru",
        "artifact",
    ),
    PlanCinemaNodeSpec(
        "repair",
        "pk_repair",
        "Задания целостности",
        "scenario_integrity_repair_ru",
        "artifact",
    ),
    PlanCinemaNodeSpec("camera", "pk_camera", "Камера", "camera_plan_ru", "artifact"),
    PlanCinemaNodeSpec(
        "backgrounds", "pk_backgrounds", "Фоны", "plan_backgrounds", "artifact"
    ),
    PlanCinemaNodeSpec("qc", "pk_qc", "QC", "shots_qc_plan_ru", "project_file"),
    PlanCinemaNodeSpec(
        "style", "pk_style", "Стиль", "style_noir_watercolour_16_09", "artifact"
    ),
    PlanCinemaNodeSpec("report", "pk_report", "Отчёт", None, "artifact"),
    PlanCinemaNodeSpec("fix", "pk_fix", "Правки кадров", "shots_fix_plan_ru", "project_file"),
    PlanCinemaNodeSpec(
        "check", "pk_check", "Проверка", "shots_check_plan_ru", "project_file"
    ),
    PlanCinemaNodeSpec(
        "prompts", "pk_prompts", "Промты картинок", "image_prompts_plan_ru", "project_file"
    ),
    PlanCinemaNodeSpec(
        "prompts_v2", "pk_prompts_v2", "Промты картинок · камера",
        "image_prompts_camera_v2_ru", "project_file"
    ),
)

_BY_KIND: dict[str, PlanCinemaNodeSpec] = {spec.kind: spec for spec in NODE_SPECS}
_BY_SUFFIX: dict[str, PlanCinemaNodeSpec] = {spec.suffix: spec for spec in NODE_SPECS}

#: Полный ключ ноды (``pk_scenes``) или id (``n_excel_gpt_pk_scenes``).
_BY_KEY: dict[str, PlanCinemaNodeSpec] = {}
for _spec in NODE_SPECS:
    _BY_KEY[_spec.local_key] = _spec
    _BY_KEY[_spec.node_id] = _spec

#: Промт «Шотов» для актуальной Логики (``сцены[].единицы[]``). Старый
#: ``таймлайн`` продолжает использовать основной ``scenes_to_frames_plan_ru``.
SHOTS_UNITS_PROMPT = "scenes_to_frames_plan_units_ru"
_SHOTS_UNITS_SPEC = replace(_BY_KIND["shots"], prompt_variant=SHOTS_UNITS_PROMPT)


def _shots_spec(units_mode: bool) -> PlanCinemaNodeSpec:
    """Спека промта «Шотов» под формат входа Логики."""
    return _SHOTS_UNITS_SPEC if units_mode else _BY_KIND["shots"]

#: Ноды без модели: «Стиль» пишет код (промт-вариант — имя файла стиля), «Отчёт» — HTML.
CODE_ONLY_KINDS: frozenset[str] = frozenset({"style", "report", "prompts", "prompts_v2", "camera", "audit_lf", "logic_audit"})

#: Подпись источника входа «Сцен» в тексте результата.
_INPUT_KIND_RU: dict[str, str] = {
    "topic": "«Тема»",
    "plan": "«Сценарий»",
    "project_plan": "план проекта",
}

#: Легаси-суффиксы script_frames_qc (v1 ``_fw_*`` и v3 ``_sfq3_*``).
LEGACY_SUFFIXES: tuple[str, ...] = (
    "_fw_boundaries",
    "_fw_script",
    "_fw_check_script",
    "_fw_action",
    "_fw_shots",
    "_fw_frames",
    "_fw_qc",
    "_fw_style",
    "_fw_report",
    "_sfq3_plan",
    "_sfq3_script",
    "_sfq3_shots",
)


def plan_cinema_node_specs() -> tuple[PlanCinemaNodeSpec, ...]:
    """Все ноды группы в порядке цепочки."""
    return NODE_SPECS


def plan_cinema_node_ids() -> tuple[str, ...]:
    """id нод группы (``n_excel_gpt_pk_*``)."""
    return tuple(spec.node_id for spec in NODE_SPECS)


def is_plan_cinema_node(node_key: str | None) -> bool:
    """Нода принадлежит группе ``plan_cinema``?

    Ключ — полный (``pk_scenes``) или id ноды (``n_excel_gpt_pk_scenes``);
    «оканчивается на ``_pk_*``» сравнивается по границе слова, чтобы
    ``n_excel_gpt_pk_unknown`` не считалась своей.
    """
    return plan_cinema_node_spec(node_key) is not None


def plan_cinema_node_spec(node_key: str | None) -> PlanCinemaNodeSpec | None:
    """Описание ноды по id или local_key; ``None`` — чужая нода."""
    key = str(node_key or "").strip()
    return _BY_KEY.get(key)


def plan_cinema_node_kind(node_key: str | None) -> str:
    """Короткий вид ноды: ``scenes``, ``cast``… или пустая строка."""
    spec = plan_cinema_node_spec(node_key)
    return spec.kind if spec else ""


# ── Активация и конфликт групп ──────────────────────────────────────────────


def _canvas_node_ids(meta: Any) -> list[str]:
    """id нод канваса из ``meta.canvas_graph`` (пусто — графа нет)."""
    if not isinstance(meta, dict):
        return []
    graph = meta.get("canvas_graph")
    if not isinstance(graph, dict):
        return []
    nodes = graph.get("nodes")
    if not isinstance(nodes, list):
        return []
    return [
        str(node.get("id") or "")
        for node in nodes
        if isinstance(node, dict) and str(node.get("id") or "").strip()
    ]


def _is_legacy_node(node_id: str) -> bool:
    return any(node_id.endswith(suffix) for suffix in LEGACY_SUFFIXES)


def mixed_group_conflict_error(meta: Any) -> str | None:
    """Ошибка, если на канвасе plan_cinema и script_frames_qc одновременно.

    CONTRACT.md §6: молча выбирать группу нельзя. ``None`` — конфликта нет.
    """
    keys = _canvas_node_ids(meta)
    own = sorted({key for key in keys if is_plan_cinema_node(key)})
    legacy = sorted({key for key in keys if _is_legacy_node(key)})
    if not (own and legacy):
        return None
    return (
        "На канвасе одновременно plan_cinema (_pk_*) и script_frames_qc "
        f"(v1 _fw_* / v3 _sfq3_*): plan_cinema={own[:5]}, script_frames_qc={legacy[:5]}. "
        "Так нельзя: раннер не выбирает группу молча. Оставь на канвасе одну схему."
    )


def source_mode(meta: Any) -> str:
    """Режим источника из meta: ``plan`` или ``voiceover`` (по умолчанию)."""
    if isinstance(meta, dict) and meta.get(SOURCE_MODE_KEY) == PLAN_MODE:
        return PLAN_MODE
    return "voiceover"


def assert_plan_cinema_activation(meta: Any, node_key: str | None = None) -> None:
    """Проверить, что нода plan_cinema может запускаться на этом канвасе.

    ``ValueError``, если смешаны группы или нет ``meta.source_mode="plan"``:
    молчаливый запуск режима плана на закадровом проекте запрещён.
    """
    error = mixed_group_conflict_error(meta)
    if error:
        raise ValueError(error)
    if node_key is not None and not is_plan_cinema_node(node_key):
        return
    if source_mode(meta) != PLAN_MODE:
        raise ValueError(
            f"нода {node_key or 'plan_cinema'} есть на канвасе, но режим плана "
            f"выключен: нет meta.{SOURCE_MODE_KEY} == {PLAN_MODE!r}. Вставь группу "
            f"{GROUP_ID} (она ставит флаг) или убери _pk_* ноды; молча запускать "
            "режим плана на закадровом проекте нельзя."
        )


# ── Результат ноды и общие помощники ────────────────────────────────────────


@dataclass
class NodeResult:
    """Итог обработчика ноды для ``run_plan_cinema_node``."""

    gate_status: str = "pass"
    reply_text: str = ""
    output_paths: list[Path] = field(default_factory=list)
    meta_patch: dict[str, Any] = field(default_factory=dict)


def _apply():
    from app.services.plan_cinema import apply as plan_apply

    return plan_apply


def _gates():
    from app.services.plan_cinema import gates

    return gates


def _source():
    from app.services.plan_cinema import source

    return source


def _split():
    """Чистые функции резки плана: разметка P1…Pn, разбор ответа, гейт."""
    from app.services import plan_scenes

    return plan_scenes


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _scene_dict(frame: Any) -> dict[str, Any]:
    """Сцена ``Frame`` → JSON-вход промтов по CONTRACT.md §3."""
    attrs = frame.attrs if isinstance(frame.attrs, dict) else {}
    participants = attrs.get("персонажи") or []
    if isinstance(participants, str):
        import ast

        try:
            participants = ast.literal_eval(participants)
        except (ValueError, SyntaxError) as exc:
            raise RuntimeError("Повреждён список персонажей сцены: требуется восстановление") from exc
    if not isinstance(participants, list) or any(
        not isinstance(code, str) or not re.fullmatch(r"c\d{2,}", code) for code in participants
    ):
        raise RuntimeError("Повреждён список персонажей сцены: ожидается список кодов cNN")
    return {
        "id": str(frame.uuid or ""),
        "номер": int(frame.number or 0),
        "место": str(attrs.get("место") or ""),
        "персонажи": list(participants),
        "предметы": list(attrs.get("предметы") or []),
        "событие": str(attrs.get("событие") or ""),
        "примечание": str(attrs.get("примечание") or ""),
        "сцена": str(attrs.get("сцена") or ""),
        "id_плана": list(attrs.get("id_плана") or []),
        "фон": str(attrs.get("фон") or ""),
    }


    # Владелец 2026-11-20: требование «есть реплика в плане — тип не „нет“»
    # отключено (plan_text="" в гейте). Новые проверки — только с разрешения.

_TIME_WORDS = (
    "рассвет",
    "утро",
    "день",
    "полдень",
    "вечер",
    "сумерки",
    "закат",
    "ночь",
    "полночь",
)


def _time_of_day(place: str) -> str:
    """Время суток из описания места: «спальня, ночь, ложе…» → «ночь».

    Фон задаёт свет, поэтому одна локация в разное время суток — это разные
    фоны. Без времени в ключе ночная сцена получала рассветный фон соседней.
    """
    text = str(place or "").lower()
    for word in _TIME_WORDS:
        if word in text:
            return word
    return ""


def _place_group_key(place: str) -> str:
    """Локация места: «внутри каменного дома Куси, утро, дверь…» → «внутри каменного дома куси».

    Сцены одного места различаются хвостом деталей (время, что стоит рядом),
    а фон один на локацию. Берём часть до первой запятой, нижний регистр,
    кавычки и лишние пробелы снимаем.
    """
    head = str(place or "").split(",")[0]
    head = head.replace("«", "").replace("»", "").replace('"', "")
    return " ".join(head.split()).strip().lower()


def _canonical_location_name(place: str) -> str:
    """Короткое каноническое имя локации из описания места.

    «Каюта Лоргара, ночь, свет экрана» → «Каюта Лоргара»; время, свет и
    состояние — части ``место``/``обстановки``, а не названия локации.
    """
    head = str(place or "").split(",")[0]
    head = head.replace("«", "").replace("»", "").replace('"', "")
    return " ".join(head.split()).strip()


_HEADING_RE = re.compile(
    r"^\s*(?:\d+[.)]\s*)?(?:ИНТ|НАТ|INT|EXT)[./\s]\s*(?P<loc>[^—–\n]+)",
    re.IGNORECASE,
)


def _plan_location(points_by_code: dict[str, str], refs: Sequence[str]) -> str:
    """Локация из шапки плана: ``ИНТ. КАМЕННЫЙ ДОМ КУСИ — УТРО`` → «каменный дом куси».

    План — источник правды о месте: в нём шапка написана кодом сценария, а
    «место» сцены — это уже описание для кадра. Группируем фоны по локации
    из шапки, а не по тексту описания.
    """
    for code in refs:
        match = _HEADING_RE.match(points_by_code.get(str(code), ""))
        if match:
            loc = " ".join(match.group("loc").split()).strip().lower()
            if loc:
                return loc
    return ""


def _speech_of(frame: Any) -> dict[str, Any]:
    attrs = frame.attrs if isinstance(frame.attrs, dict) else {}
    speech = attrs.get("речь")
    if isinstance(speech, dict):
        return speech
    return {"тип": "нет", "реплики": []}


def _scene_location_key(scene: Mapping[str, Any], plan_by_code: Mapping[str, str]) -> str:
    """Ключ локации сцены: место из шапки плана (или первые слова места) + время суток.

    Локация, а не сцена: кадры одной локации получают один фон, а время суток —
    часть локации, потому что задаёт свет (``plan_backgrounds.md``, правило 5).
    """
    place = " ".join(str(scene.get("место") or "").split()).strip()
    refs = [str(code) for code in (scene.get("id_плана") or [])]
    base = _plan_location(dict(plan_by_code), refs) or _place_group_key(place)
    time_of_day = _time_of_day(place)
    return f"{base} · {time_of_day}" if time_of_day else base


def _flat_text(value: Any) -> str:
    """Строка для входа модели: пробелы схлопнуты, текст идёт целиком.

    Никакой обрезки: «Фоны» собирают локацию из кадров, и отрезанный хвост
    описания («…») — это потерянные данные, а не экономия бюджета. Промт
    собирается из полных полей карточки.
    """
    return " ".join(str(value or "").split())


def _background_placeholder(scene: Mapping[str, Any]) -> dict[str, Any]:
    """Фон-заглушка для сцены, у которой карточки ещё нет.

    «Фоны» стоят **после** «Шотов»: фон собирается из кадров, поэтому на первом
    прогоне карточки нет. Кадры строятся от места сцены, код фона проставит
    нода «Фоны» после раскадровки.
    """
    return {
        "id": "",
        "место": str(scene.get("место") or ""),
        "описание": "",
        "свет": "",
        "время": "",
        "промт": "",
        "нет_карточки": True,
    }


def _frames_of(frame: Any) -> list[dict[str, Any]]:
    attrs = frame.attrs if isinstance(frame.attrs, dict) else {}
    kadry = attrs.get("кадры")
    return [row for row in kadry if isinstance(row, dict)] if isinstance(kadry, list) else []


def _shots_artifact_kadry(project: Any, node_key: str) -> dict[str, list[dict[str, Any]]]:
    """Кадры из артефакта «Шотов» по uuid сцены — запасной вход ноды «Фоны».

    Основной вход — ``Frame.attrs["кадры"]`` в БД. Артефакт нужен, когда шаг
    кадров записал ответ, но до БД он не доехал (упал коммит, ручной прогон).
    """
    spec = _BY_KIND["shots"]
    for key in (spec.node_id, spec.local_key):
        payload = _apply().read_artifact(project, key, ARTIFACT_SHOTS)
        if not isinstance(payload, Mapping):
            continue
        out: dict[str, list[dict[str, Any]]] = {}
        for op in payload.get("ops") or []:
            if not isinstance(op, Mapping):
                continue
            uuid = str(op.get("frame_uuid") or "").strip()
            raw_fields = op.get("fields")
            fields: Mapping[str, Any] = raw_fields if isinstance(raw_fields, Mapping) else {}
            raw_kadry = fields.get("кадры")
            if uuid and isinstance(raw_kadry, list):
                out[uuid] = [dict(row) for row in raw_kadry if isinstance(row, Mapping)]
        if out:
            return out
    return {}


def _registry_list(characters: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return [characters[code] for code in sorted(characters)]


def _logic_location_info(
    scene: Mapping[str, Any], spatial_plan: Mapping[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Код и название локации сцены для входа логики.

    ``location_id`` — код локации из ноды «Локации». Если нода ещё не
    записала привязку, остаётся пустой код: выдумывать его нельзя.
    """
    binding = (spatial_plan.get("scenes") or {}).get(str(scene.get("номер") or "")) or {}
    location_id = str(binding.get("location_id") or "").strip()
    passport = (spatial_plan.get("locations") or {}).get(location_id) or {}
    if not location_id:
        location_id = str(passport.get("id") or "").strip()
    place = str(scene.get("место") or "").strip()
    name = str(
        passport.get("name")
        or passport.get("название")
        or _canonical_location_name(place)
        or location_id
    ).strip()
    return (
        {
            "код": location_id or None,
            "название": name,
        },
        dict(passport) if isinstance(passport, Mapping) else {},
    )


def _logic_location_registry(
    scenes: Sequence[Mapping[str, Any]], spatial_plan: Mapping[str, Any]
) -> list[dict[str, Any]]:
    plan_locations = spatial_plan.get("locations") or {}
    names: dict[str, str] = {}
    for scene in scenes:
        location = scene.get("локация") or {}
        if not isinstance(location, Mapping):
            continue
        code = str(location.get("код") or "").strip()
        name = str(location.get("название") or "").strip()
        if code and code not in names:
            names[code] = name
    registry: list[dict[str, Any]] = []
    seen: set[str] = set()
    for code, card in plan_locations.items():
        code = str(code).strip()
        if not code or code in seen:
            continue
        seen.add(code)
        card = card if isinstance(card, Mapping) else {}
        name = names.get(code) or str(
            card.get("name") or card.get("название") or code
        ).strip()
        registry.append({"код": code, "название": name})
    for code, name in names.items():
        if code not in seen:
            seen.add(code)
            registry.append({"код": code, "название": name or code})
    return registry


def _logic_item_name(value: Any) -> str:
    """Название предмета из ``project.item_descriptions`` («название — описание»)."""
    text = str(value or "").strip()
    if not text:
        return ""
    for sep in (" — ", " – "):
        if sep in text:
            head = text.split(sep, 1)[0].strip()
            if head:
                return head
    return text


def _logic_item_registry(
    project: Any, scenes: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Реестр предметов для логики: готовые описания проекта + предметы сцен.

    Коды ``p01…`` назначаются один раз на этот вход. Если предмет уже есть
    в сцене, он получает тот же код, что и в реестре.
    """
    registry: list[dict[str, Any]] = []
    seen: set[str] = set()
    descriptions = getattr(project, "item_descriptions", None) or []
    if isinstance(descriptions, list):
        for description in descriptions:
            name = _logic_item_name(description)
            if not name or name in seen:
                continue
            seen.add(name)
            registry.append({"код": f"p{len(registry) + 1:02d}", "название": name})
    for scene in scenes:
        for item in scene.get("предметы") or []:
            name = str(
                item.get("название") or item.get("name")
                if isinstance(item, Mapping)
                else item
            ).strip()
            if not name or name in seen:
                continue
            seen.add(name)
            registry.append({"код": f"p{len(registry) + 1:02d}", "название": name})
    return registry


#: Секция «Диалог: …» пункта плана до следующей «Вставка:» или конца пункта.
_DIALOGUE_SECTION_RE = re.compile(r"Диалог:\s*(.*?)(?:\s*Вставка:|$)", re.S)


def _dialogue_text_of_point(text: str) -> str:
    """Текст словесного действия из пункта плана (пусто, если «Диалог: нет»)."""
    match = _DIALOGUE_SECTION_RE.search(str(text or ""))
    if not match:
        return ""
    value = match.group(1).strip().strip(".")
    if not value or value.lower().startswith("нет"):
        return ""
    return value


def _speech_points_owners(
    scenes: Sequence[dict[str, Any]],
    plan_by_code: dict[str, str],
    characters: dict[str, dict[str, Any]],
) -> dict[str, int]:
    """Пункт плана → номер сцены, которая отыгрывает его речь.

    Один пункт плана часто разложен на несколько сцен (воспоминание + реакция),
    и модель повторяла одну и ту же реплику в каждой. Владельцем словесного
    действия становится сцена, где есть названные в плане говорящие; остальным
    сценам того же пункта промт прямо говорит «речь уже отыграна — тип нет».
    """
    by_point: dict[str, list[dict[str, Any]]] = {}
    for scene in scenes:
        for code in scene.get("id_плана") or []:
            by_point.setdefault(str(code), []).append(scene)

    owners: dict[str, int] = {}
    for code, group in by_point.items():
        dialogue = _dialogue_text_of_point(plan_by_code.get(code, ""))
        if not dialogue:
            continue
        mentioned = {
            key
            for key, card in characters.items()
            if str(card.get("имя") or "").split(",")[0].strip()
            and str(card.get("имя") or "").split(",")[0].strip() in dialogue
        }

        def _score(scene: dict[str, Any]) -> tuple[int, int]:
            persons = {str(item) for item in scene.get("персонажи") or []}
            return (
                len(persons & mentioned),
                -int(scene.get("номер") or 0),
            )

        best = max(group, key=_score)
        owners[code] = int(best.get("номер") or 0)
    return owners


def _retry_block(problems: Sequence[str]) -> str:
    if not problems:
        return ""
    return (
        "\n\n### ИСПРАВЬ ПРЕДЫДУЩИЙ ОТВЕТ\n"
        + "\n".join(f"- {item}" for item in problems)
        + "\nВерни ответ заново целиком, только JSON, без пояснений."
    )


def _read_group_prompt(project: Any, name: str | None) -> str:
    """Файл промта группы ``plan_cinema``: ``templates/node_groups/plan_cinema/<name>.md``.

    Плюс то, что даёт обычное чтение промта (стилевые переменные, тема):
    без этого в промт не попадут ``{{ТЕМА}}`` и подстановки стиля.
    """
    from app.services.prompt_library import node_group_prompts_dir

    clean = str(name or "").strip()
    if not clean:
        raise FileNotFoundError("не задан промт-вариант ноды")
    path = node_group_prompts_dir(GROUP_ID) / f"{clean}.md"
    if not path.is_file():
        raise FileNotFoundError(str(path))
    text = path.read_text(encoding="utf-8")
    try:
        from app.services.excel_gpt_node import EXCEL_GPT_STEP_CODE
        from app.services.gpt_text_builder import inject_topic_placeholders
        from app.services.prompt_style_vars import apply_style_vars

        meta = getattr(project, "meta", None) or {}
        text = apply_style_vars(text, path, meta, EXCEL_GPT_STEP_CODE, clean)
        text = inject_topic_placeholders(text, str(getattr(project, "topic", None) or ""))
    except Exception:  # noqa: BLE001 — подстановки не критичны для чтения промта
        logger.debug("plan_cinema: подстановки промта %s пропущены", clean, exc_info=True)
    return text


def _read_master(project: Any, node_key: str, spec: PlanCinemaNodeSpec) -> str:
    """Промт именно этой ноды: явный выбор/текст, затем её шаблон группы.

    Общий Excel default не подменяет агента группы; явно выбранный, но
    отсутствующий вариант вызывает ошибку вместо молчаливой подстановки.
    """
    from app.services.plan_cinema.prompt_resolution import resolve_group_prompt

    try:
        text = resolve_group_prompt(project, node_key, spec)
    except FileNotFoundError as exc:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: не найден промт "
            f"{spec.prompt_variant!r} в папке группы {GROUP_ID}"
        ) from exc
    text = str(text or "").strip()
    if not text:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: пустой промт "
            f"{spec.prompt_variant!r}"
        )
    return text


def _render(master: str, **context: Any) -> str:
    from app.services.prompts import render_prompt

    return render_prompt(master, **context)


#: Модель группы: GPT 6.1 Sol со средним мышлением (CONTRACT.md §2).
#: Берётся с канвас-ноды; если на канвасе забыли — падаем на это значение,
#: а не на дефолт «Работы с GPT» (там gpt-5.6-sol без мышления).
#: Именно ``gpt-6.1-sol``: на канвасе группа пишет ``gpt-6.1-sol-52pay``, но
#: маршрут 52pay в этом инстансе не поднят (в .env ключ лежит как
#: ``PAY52_GPT_API_KEY``, а Settings ждёт ``PAY52_GPT_KEY``), поэтому запрос
#: уходил в шлюз с литералом неизвестной модели и падал HTTP 400. Каталог
#: знает ``gpt-6.1-sol`` (алиас vibecode) — этот путь в инстансе рабочий.
DEFAULT_MODEL_ID = "gpt-6.1-sol"
DEFAULT_REASONING_EFFORT = "medium"
# Модели, которые группа считает «своими»: выбор с канваса принимается только
# из этого набора, иначе берётся DEFAULT_MODEL_ID.
ALLOWED_MODEL_IDS = frozenset({"gpt-6.1-sol-52pay", "gpt-6.1-sol"})


def _is_text_choice(model_id: str) -> bool:
    """Текстовая ли модель: каталог знает её как ``kind == "text"`` либо есть
    маршрут pay52 (у части id каталога нет, но шлюз её принимает)."""
    from app.services.pay52_routes import resolve_text
    from app.services.vibecode_catalog import find_model

    found = find_model(model_id)
    if found:
        return str(found.get("kind") or "") == "text"
    return resolve_text(model_id) is not None


def _node_canvas_data(project: Any, node_key: str) -> dict[str, Any]:
    """``data`` ноды с канваса проекта (без WorkflowRun)."""
    from app.services.vibecode_catalog import find_canvas_node

    meta = getattr(project, "meta", None) or {}
    node = find_canvas_node(meta, node_key=node_key)
    data = node.get("data") if isinstance(node, dict) and isinstance(node.get("data"), dict) else node
    return data if isinstance(data, dict) else {}


def node_model_pinned(project: Any, node_key: str) -> bool:
    """Человек выбрал модель на канвасе руками (флаг ``modelPinned``).

    Явный выбор сильнее и белого списка группы, и аварийного env-обхода
    провайдера: иначе «поставил Opus 5.5» молча работал
    бы gpt-6.1-sol — именно так выбор человека и терялся.
    """
    return bool(_node_canvas_data(project, node_key).get("modelPinned"))


def _routable_model_id(raw: str) -> str | None:
    """id модели, который каталог/маршруты действительно знают.

    Канвас группы хранит ``gpt-6.1-sol-52pay`` (суффикс наоборот относительно
    каталожного ``-pay52``); без этой нормализации id уезжал в шлюз литералом
    и получал ``unknown model``. Возвращаем первый вариант, на который есть
    маршрут, иначе ``None`` — вызывающий возьмёт DEFAULT_MODEL_ID.
    """
    want = (raw or "").strip()
    if not want:
        return None
    from app.services.pay52_routes import resolve_text
    from app.services.vibecode_catalog import find_model

    candidates = [want]
    flipped = want.replace("-52pay", "-pay52")
    if flipped != want:
        candidates.append(flipped)
    for cand in candidates:
        if find_model(cand) is not None or resolve_text(cand) is not None:
            return cand
    return None


def node_llm_choice(project: Any, node_key: str) -> tuple[str | None, str | None]:
    """Модель и сила мышления ноды: приоритет у выбора на канвасе, но только
    если там стоит наша модель 52pay.

    Иначе UI-дефолт каталога (``gpt-5.6-sol`` без мышления) перебивал бы выбор
    человека: ноды группы после вставки выглядели «сброшенными» на другую
    модель. Поэтому чужая модель с канваса игнорируется, а сила мышления
    берётся с канваса, если задана явно.
    """
    from app.services.vibecode_catalog import find_canvas_node

    meta = getattr(project, "meta", None) or {}
    node = find_canvas_node(meta, node_key=node_key)
    data = node.get("data") if isinstance(node, dict) and isinstance(node.get("data"), dict) else node
    data = data if isinstance(data, dict) else {}
    raw_model = _routable_model_id(
        str(data.get("modelId") or data.get("model_id") or "")
    )
    raw_effort = str(
        data.get("reasoningEffort") or data.get("reasoning_effort") or ""
    ).strip().lower()
    # Мышление читаем сами: штатный ``read_node_reasoning_effort`` на пустом
    # значении отдаёт ``high``, из-за чего «среднее» превращалось в высокое.
    effort = {
        "low": "low",
        "med": "medium",
        "medium": "medium",
        "high": "high",
        "ultra": "xhigh",
        "xhigh": "xhigh",
    }.get(raw_effort) or DEFAULT_REASONING_EFFORT
    pinned = bool(data.get("modelPinned"))
    if raw_model in ALLOWED_MODEL_IDS:
        return raw_model, effort
    # Явный пин с канваса (например, Claude Opus 5.5) — это выбор человека,
    # а не UI-дефолт: принимаем любую текстовую модель, на которую есть маршрут.
    if pinned and raw_model and _is_text_choice(raw_model):
        return raw_model, effort
    return DEFAULT_MODEL_ID, effort


async def _ask_text(project: Any, node_key: str, prompt: str, accompanying: str) -> str:
    """Один вызов модели текстом; JSON разбирает вызывающий обработчик.

    Модель и сила мышления берутся из ``node_llm_choice``: каталог сам по себе
    подставляет ``gpt-5.6-sol`` без мышления, поэтому override ставим явно,
    иначе выбор «52pay 6.1 среднее» не доезжает до запроса.
    """
    from app.services.gpt_operator_client import run_operator_api
    from app.services.llm_override import NodeLlmOverride, use_override
    from app.services.vibecode_catalog import find_model

    model_id, effort = node_llm_choice(project, node_key)
    found = find_model(str(model_id)) or {}
    # Маршрут берём из настроек (.env читает pydantic), а не только из os.environ:
    # PLAN_CINEMA_TEXT_PROVIDER в .env иначе не долетает до процесса.
    from app.settings import settings as _settings_provider

    forced_provider = str(
        getattr(_settings_provider, "plan_cinema_text_provider", "")
        or os.environ.get("PLAN_CINEMA_TEXT_PROVIDER")
        or ""
    ).strip().lower()
    pinned_same_model_route = (
        forced_provider == "vibecode"
        and node_model_pinned(project, node_key)
        and str(found.get("api_model") or model_id) == "gpt-6.1-sol"
    )
    if forced_provider in ("kie", "vibecode") and node_model_pinned(project, node_key) and not pinned_same_model_route:
        # Аварийный обход шлюза — для дефолтной модели группы. Явный пин
        # человека (например, Claude Opus 5.5) он не перебивает: иначе выбор
        # на канвасе молча превращался в gpt-6.1-sol.
        logger.info(
            "[#%s] %s: модель закреплена на канвасе (%s) — аварийный обход "
            "PLAN_CINEMA_TEXT_PROVIDER=%s не применяю",
            getattr(project, "id", "?"),
            node_key,
            model_id,
            forced_provider,
        )
        forced_provider = ""
    if pinned_same_model_route:
        ov = NodeLlmOverride(
            model_id=str(model_id),
            channel=str(found.get("channel") or "stable"),
            kind="text",
            provider="vibecode",
            label=str(found.get("display_name") or found.get("label") or model_id),
            reasoning_effort=effort,
        )
    elif forced_provider in ("kie", "vibecode"):
        # Аварийный обход шлюза 52pay: он режет валидацию промта (HTTP 400 на
        # сценах с оружием) и таймаутит (524 по 3-4 мин). Env-переключатель
        # гоняет текстовые ноды группы через kie (gpt-5-6-sol) или vibecode
        # (та же модель gpt-6.1-sol, другой шлюз); без переменной поведение
        # прежнее (52pay, gpt-6.1-sol).
        if forced_provider == "kie":
            model_id, effort, found = "gpt-5-6-sol", "medium", {}
            label = "kie gpt-5-6-sol"
        else:
            model_id, effort, found = "gpt-6.1-sol", "medium", {}
            label = "vibecode gpt-6.1-sol"
        ov = NodeLlmOverride(
            model_id=model_id,
            channel="stable",
            kind="text",
            provider=forced_provider,
            label=label,
            reasoning_effort=effort,
        )
    else:
        ov = NodeLlmOverride(
            model_id=str(model_id),
            channel=str(found.get("channel") or "stable"),
            kind="text",
            provider=str(found.get("provider") or "52pay"),
            label=str(found.get("display_name") or found.get("label") or model_id),
            reasoning_effort=effort,
        )
    with use_override(ov):
        # Жёсткая стена на один вызов. Шлюзы (52pay) умеют молча держать
        # соединение: httpx идёт с read=None, и без своего таймаута нода
        # висит часами (21.11 «Проверка» стояла 3 ч с одной зависшей пачкой).
        wall_s = float(os.environ.get("PLAN_CINEMA_CALL_TIMEOUT_S") or 0) or float(
            getattr(_settings_provider, "gpt_timeout_s", 0) or 0
        ) or 600.0
        # Длинный ответ 52pay рвётся шлюзом по 524 (две минуты без байт). Стрим
        # держит соединение дельтами: тот же chat/completions, но stream=true.
        from app.services.shot_stream_context import shotstream

        stream_dir = Path(str(getattr(_settings_provider, "data_dir", "data"))) / "plan_cinema_stream"
        try:
            with shotstream(stream_dir, strict=False):
                res = await asyncio.wait_for(
                    run_operator_api(
                        project_dir=Path(project.data_dir),
                        node_key=node_key,
                        role="work",
                        output_mode="text",
                        prompt=prompt,
                        accompanying=accompanying,
                        input_paths=[],
                        auto_pack=False,
                    ),
                    timeout=max(60.0, wall_s),
                )
        except TimeoutError as exc:
            raise RuntimeError(
                f"#{getattr(project, 'id', '?')} {node_key}: таймаут ответа модели "
                f"({int(max(60.0, wall_s))} с) — шлюз не ответил"
            ) from exc
    logger.info(
        "[#%s] %s: модель %s, мышление %s",
        getattr(project, "id", "?"),
        node_key,
        model_id,
        effort,
    )
    text = str(res.reply_text or "").strip()
    if not text:
        raise RuntimeError(f"#{getattr(project, 'id', '?')} {node_key}: пустой ответ модели")
    return text


async def _ask_json(project: Any, node_key: str, prompt: str, accompanying: str) -> dict:
    """Вызов модели с разбором JSON-объекта (с спасением обрезанного хвоста)."""
    from app.services.ai_result_io import parse_json_object
    from app.services.db_apply import close_truncated_json

    text = await _ask_text(project, node_key, prompt, accompanying)
    try:
        payload = parse_json_object(text)
    except ValueError as exc:
        payload = close_truncated_json(text)
        if not isinstance(payload, dict):
            raise RuntimeError(
                f"#{getattr(project, 'id', '?')} {node_key}: модель вернула не JSON ({exc})"
            ) from exc
    if not isinstance(payload, dict):
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: ответ модели — не JSON-объект"
        )
    return payload


def _parallel_limits(project: Any | None = None) -> tuple[int, float]:
    """Размер пачки и пауза между пачками для per-scene вызовов модели.

    ``PLAN_CINEMA_SCENES_PARALLEL`` (default 4) — сколько сцен спрашиваем у
    модели одновременно; ``1`` включает старое серийное поведение.
    ``PLAN_CINEMA_SCENES_STAGGER`` (default 1.0) — пауза между пачками, сек.

    Env задаёт поведение процесса, но переключать режим без рестарта нужно для
    A/B: если переменных нет, читаем ``data/plan_cinema_parallel.json``
    (``{"parallel": 1, "stagger": 1.0}``) — один и тот же сервер, разные
    прогоны. Файл опционален, битый файл — дефолт.

    Параллельны только вызовы модели. Запись в БД всегда идёт после пачки и
    строго в порядке сцен: сессия SQLAlchemy async не терпит конкурентных
    flush, а порядок правок должен быть предсказуемым.
    """
    raw_size = str(os.environ.get("PLAN_CINEMA_SCENES_PARALLEL") or "").strip()
    raw_stagger = str(os.environ.get("PLAN_CINEMA_SCENES_STAGGER") or "").strip()
    if not raw_size or not raw_stagger:
        try:
            from app.settings import settings as _settings

            path = Path(_settings.data_dir) / "plan_cinema_parallel.json"
            if path.is_file():
                config = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(config, dict):
                    if not raw_size:
                        raw_size = str(config.get("parallel") or "").strip()
                    if not raw_stagger:
                        raw_stagger = str(config.get("stagger") or "").strip()
        except (OSError, ValueError):
            logger.warning("plan_cinema: plan_cinema_parallel.json не прочитан — дефолт")
    try:
        size = int(raw_size) if raw_size else 4
    except ValueError:
        size = 4
    try:
        stagger = float(raw_stagger) if raw_stagger else 1.0
    except ValueError:
        stagger = 1.0
    return max(1, size), max(0.0, stagger)


async def _run_in_batches(
    items: Sequence[Any],
    worker: Any,
    commit: Any,
    *,
    size: int,
    stagger: float,
    project_id: Any = "?",
    node_key: str = "",
    label: Any = None,
    commit_as_completed: bool = False,
    rolling: bool = False,
    launch_interval: float | None = None,
    accepted_keys: Sequence[str] = (),
) -> list[Any]:
    """Прогнать ``items`` через ``worker`` пачками по ``size`` и закоммитить.

    Внутри пачки — ``asyncio.gather`` (только вызовы модели, без записи),
    между пачками — пауза ``stagger``. После пачки результаты идут в
    ``commit`` по одному и строго в порядке ``items``: сессия SQLAlchemy async
    не терпит конкурентных flush, а порядок правок должен быть предсказуемым.
    При ``size <= 1`` поведение прежнее серийное (вызов → запись → следующий).
    Исключение из ``worker``/``commit`` не глотается: нода падает.
    Опция ``launch_interval`` запускает по одной сцене через заданный интервал
    без лимита активных сцен; готовые результаты пишет только координатор.

    На каждую сцену пишется INFO: номер пачки, сцена, время вызова и время
    записи — по журналу видно, где именно ушло время (модель или БД).
    ``label`` — функция «item → метка сцены» для этого лога.
    """
    from app.services.node_progress import accept_root, begin_roots, progress_root

    begin_roots(len(items) + len(accepted_keys))
    for key in accepted_keys:
        accept_root(key)
    root_keys: dict[int, list[str]] = {}
    for position, item in enumerate(items):
        scene = item.get("scene") if isinstance(item, dict) else None
        identity = (scene.get("id") or scene.get("номер")) if isinstance(scene, dict) else None
        key = f"scene:{identity}" if identity is not None else str(position)
        root_keys.setdefault(id(item), []).append(key)
    result_roots: dict[int, list[str]] = {}
    done: list[Any] = []
    llm_ms_holder: list[int] = [0]

    def _scene_label(item: Any, position: int) -> Any:
        if callable(label):
            try:
                return label(item)
            except Exception:  # noqa: BLE001 — лог не должен валить прогон
                return position + 1
        return position + 1

    async def _timed(item: Any) -> tuple[Any, int]:
        started = time.perf_counter()
        root = root_keys[id(item)].pop(0)
        # A worker may make several adaptive calls or reject its final commit.
        # Only the coordinator knows when this whole logical unit is accepted.
        with progress_root(root, partial=False):
            result = await worker(item)
        result_roots.setdefault(id(result), []).append(root)
        return result, int((time.perf_counter() - started) * 1000)

    async def _commit_one(result: Any, scene: Any, pack: Any) -> None:
        started = time.perf_counter()
        accepted = await commit(result)
        root = result_roots[id(result)].pop(0)
        if accepted is not False:
            accept_root(root)
        commit_ms = int((time.perf_counter() - started) * 1000)
        # Строку хронометража пишем в loguru: stdlib-INFO этого модуля в файл
        # студии не доходит (стандартный логгер перехватывается только с
        # WARNING), а по этой строке видно, где время — в модели или в БД.
        try:
            from loguru import logger as _loguru

            _loguru.info(
                "[#{}] {}: сцена {}, пачка {} — вызов {} мс, запись {} мс",
                project_id,
                node_key,
                scene,
                pack,
                llm_ms_holder[0],
                commit_ms,
            )
        except Exception:  # noqa: BLE001 — хронометраж не должен валить ноду
            logger.info(
                "[#%s] %s: сцена %s, пачка %s — вызов %s мс, запись %s мс",
                project_id,
                node_key,
                scene,
                pack,
                llm_ms_holder[0],
                commit_ms,
            )

    if launch_interval is not None:
        # Launch independently of completions and DB writes; only this
        # coordinator commits. There is deliberately no active-scene limit.
        completed: asyncio.Queue = asyncio.Queue()
        running: dict[asyncio.Task, int] = {}
        errors: list[Exception] = []

        async def dispatch() -> None:
            try:
                for position, item in enumerate(items):
                    if position:
                        await asyncio.sleep(max(0.0, launch_interval))
                    task = asyncio.create_task(_timed(item))
                    running[task] = position
                    task.add_done_callback(completed.put_nowait)
            finally:
                completed.put_nowait(None)

        dispatcher = asyncio.create_task(dispatch())
        try:
            while not dispatcher.done() or running:
                task = await completed.get()
                if task is None:
                    continue
                position = running.pop(task)
                try:
                    result, elapsed = task.result()
                except Exception as exc:
                    errors.append(exc)
                    continue
                llm_ms_holder[0] = elapsed
                await _commit_one(result, _scene_label(items[position], position), position + 1)
                done.append(result)
            await dispatcher
        finally:
            dispatcher.cancel()
            await asyncio.gather(dispatcher, return_exceptions=True)
            for task in running:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*running, return_exceptions=True)
        if errors:
            raise errors[0]
        return done
    if rolling:
        pending_items = iter(enumerate(items))
        running: dict[asyncio.Task, int] = {}
        errors: list[Exception] = []

        def launch() -> None:
            try:
                position, item = next(pending_items)
            except StopIteration:
                return
            running[asyncio.create_task(_timed(item))] = position

        for _ in range(min(4, max(1, size))):
            launch()
        try:
            while running:
                finished, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                for task in finished:
                    position = running.pop(task)
                    try:
                        result, elapsed = task.result()
                    except Exception as exc:
                        errors.append(exc)
                        launch()
                        continue
                    # Keep API slots occupied even while the completed result
                    # is committed. Only this coroutine writes to the DB.
                    launch()
                    llm_ms_holder[0] = elapsed
                    await _commit_one(result, _scene_label(items[position], position), position + 1)
                    done.append(result)
        finally:
            for task in running:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*running, return_exceptions=True)
        if errors:
            raise errors[0]
        return done
    if size <= 1:
        for position, item in enumerate(items):
            result, llm_ms = await _timed(item)
            llm_ms_holder[0] = llm_ms
            await _commit_one(result, _scene_label(item, position), "серийно")
            done.append(result)
        return done
    for pack, start in enumerate(range(0, len(items), size), 1):
        if start:
            await asyncio.sleep(stagger)
        chunk = items[start : start + size]
        if commit_as_completed:
            async def indexed(position: int, item: Any) -> tuple[int, Any, int, Exception | None]:
                try:
                    result, elapsed = await _timed(item)
                    return position, result, elapsed, None
                except Exception as exc:
                    return position, None, 0, exc

            tasks = [asyncio.create_task(indexed(start + offset, item)) for offset, item in enumerate(chunk)]
            errors: list[Exception] = []
            try:
                for completed in asyncio.as_completed(tasks):
                    position, result, llm_ms, error = await completed
                    if error is not None:
                        errors.append(error)
                        continue
                    llm_ms_holder[0] = llm_ms
                    await _commit_one(result, _scene_label(items[position], position), pack)
                    done.append(result)
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            if errors:
                raise errors[0]
            continue
        pairs = await asyncio.gather(*(_timed(item) for item in chunk))
        for offset, (result, llm_ms) in enumerate(pairs):
            llm_ms_holder[0] = llm_ms
            await _commit_one(
                result, _scene_label(items[start + offset], start + offset), pack
            )
        done.extend(result for result, _llm_ms in pairs)
    return done


def _scenes_artifact(project: Any) -> dict[str, Any] | None:
    """Артефакт «Сцены по плану» (вход всех следующих нод)."""
    data = _apply().read_artifact(project, _BY_KIND["scenes"].node_id, ARTIFACT_SCENES)
    return data if isinstance(data, dict) else None


def _require_scenes_artifact(project: Any) -> dict[str, Any]:
    data = _scenes_artifact(project)
    if not data or not isinstance(data.get("сцены"), list) or not data["сцены"]:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')}: нет артефакта {ARTIFACT_SCENES} — "
            "сначала запусти ноду «Сцены по плану» (pk_scenes)"
        )
    return data


def _scenes_for_gate(data: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"номер": int(item.get("номер") or 0), "id_плана": list(item.get("id_плана") or [])}
        for item in data.get("сцены") or []
        if isinstance(item, dict)
    ]


# Стиль сцены: конспект вместо действия — брак, а не вкусовщина. Гейт ловит
# ровно то, что промт называет запретом, чтобы «Шоты» не разбирали пересказ.
SCENE_BANNED_PHRASES = (
    "мы видим",
    "в кадре видно",
    "эта история",
    "данный эпизод",
)


def _scene_style_problems(scenes: Sequence[dict[str, Any]]) -> list[str]:
    """Проверка запрещённого пересказа и кадрового бюджета.

    Длина текста сцены не ограничивается: короткая сцена допустима, если она
    корректно описывает действие. Кадровый бюджет проверяется только когда
    модель его прислала.
    """
    problems: list[str] = []
    for raw in scenes:
        if not isinstance(raw, dict):
            continue
        number = int(raw.get("номер") or 0)
        insert = bool(raw.get("сцена_вставка"))
        back = int(raw.get("возврат_к_сцене") or 0)
        low = str(raw.get("сцена") or "").casefold()
        for phrase in SCENE_BANNED_PHRASES:
            if phrase in low:
                problems.append(
                    f"сцена {number}: «{phrase}» — пересказ, покажи следствием поступка"
                )
    return problems


# ── Обработчики нод ─────────────────────────────────────────────────────────


def _scene_reply_problems(split: Any, text: str, points: Any, scenes: Any) -> list[str]:
    """Смысловые проверки ответа отключены.

    Оставлена только базовая целостность в :func:`parse_plan_reply`: JSON-объект
    с массивами ``пункты`` и ``сцены``. Покрытие плана, порядок кодов, полнота
    карточки, врезки и стиль больше не отбраковывают ответ модели.
    """
    return []


def _canvas_kind_node(project: Any, kind: str, *, upstream_of: str | None = None) -> str:
    """id ноды-сценария/логики на канвасе по её виду.

    Сначала ищем того, кто подведён стрелкой к ``upstream_of`` (если задан),
    затем — любую ноду этого вида. Нужен Диалогам, чтобы прочитать артефакт
    именно своей Логики-приёма, а не угадывать id.
    """
    meta = getattr(project, "meta", None)
    graph = meta.get("canvas_graph") if isinstance(meta, Mapping) else None
    nodes = graph.get("nodes") if isinstance(graph, Mapping) else None
    edges = graph.get("edges") if isinstance(graph, Mapping) else None
    kinds = {
        str(node.get("id") or ""): plan_cinema_node_kind(str(node.get("id") or ""))
        for node in (nodes or ())
        if isinstance(node, Mapping) and str(node.get("id") or "")
    }
    if upstream_of and isinstance(edges, Sequence):
        for edge in edges:
            if not isinstance(edge, Mapping):
                continue
            if str(edge.get("target") or "") != str(upstream_of):
                continue
            src = str(edge.get("source") or "")
            if kinds.get(src) == kind:
                return src
    for node_id, node_kind in kinds.items():
        if node_kind == kind:
            return node_id
    return ""


async def _run_intake(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Приём сценария в произвольной форме: проект.topic → логика и кадры.

    Вход — только пользовательский текст (``project.topic``; нода «0 · Сценарий»).
    ``general_plan``/план проекта исходником не считаются: иначе логика
    разбирала бы производный пересказ. Модель возвращает JSON-каркас; коды,
    сцены и покрытие нормализует ``scene_intake.normalize_intake``. Сцены
    материализуются в ``Frame``-ячейки, в ``attrs["логика_сцены"]`` кладётся
    полный каркас для следующих нод.
    """
    from app.services.plan_cinema import scene_intake as intake

    source = str(getattr(project, "topic", None) or "").strip()
    if not source:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: сценарий пуст — вставь текст "
            "в поле «Тема» (инспектор проекта справа) и сохрани. Вход принимает "
            "произвольный текст: рассказ, сценарий, синопсис, пересказ."
        )
    master = _read_master(project, node_key, _BY_KIND["intake"])
    # Большой сценарий нельзя отдавать одним ответом: провайдер обрывает
    # длинный JSON (P12, 16k знаков → «оборвал слишком длинный ответ»).
    # Режем по заголовкам сцен и спрашиваем каждый батч отдельно; коды
    # внутри батчей локальные, сведение — по именам (scene_intake.merge_intake_batches).
    plan = intake.split_scenario_batches(source)
    batches = list(plan.get("batches") or [])
    if not batches:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: не удалось разбить сценарий на батчи"
        )
    meta_for_prompt = {
        "название": str(getattr(project, "title", None) or ""),
        "длина_знаков": len(source),
        "режим_речи": "дословно",
        "язык": "русский",
    }
    meta_json = json.dumps(meta_for_prompt, ensure_ascii=False, indent=2)
    preface = str(plan.get("preface") or "").strip()
    context = preface or "(нет — весь текст в блоке «Сценарий»)"
    batches_total = len(batches)
    parallel_limit = 3
    semaphore = asyncio.Semaphore(parallel_limit)
    # Без этого трекер знает только total=1 и держит 0% до самого конца:
    # приём идёт 5–8 минут, а в UI всё это время висит 0%. Теперь каждый
    # принятый батч даёт свою долю (10 батчей → 10%…100%).
    from app.services.node_progress import accept_root as _accept_root
    from app.services.node_progress import begin_roots as _begin_roots

    if batches_total:
        _begin_roots(batches_total)

    async def _ask_batch(batch: Mapping[str, Any]) -> Mapping[str, Any]:
        index = int(batch.get("index") or 0)
        label = str(batch.get("label") or f"батч {index}")
        prompt = _render(
            master,
            СЦЕНАРИЙ=str(batch.get("text") or ""),
            КОНТЕКСТ=context,
            БАТЧ=f"{index} из {batches_total} · {label}",
            МЕТА=meta_json,
        )
        payload = await _ask_json(
            project,
            node_key,
            prompt,
            f"Логика-приём, батч {index}/{batches_total} ({label}): разбери только "
            "сцены из блока «Сценарий» и верни только JSON-каркас по правилам промта.",
        )
        if not isinstance(payload, Mapping) or not (payload.get("сцены") or payload.get("scenes")):
            raise RuntimeError(f"батч {index} ({label}): в ответе нет сцен")
        problems = intake.batch_payload_problems(payload)
        if problems:
            raise RuntimeError(
                f"батч {index} ({label}): " + "; ".join(problems[:6])
            )
        _accept_root(f"batch:{index}")
        return payload

    async def _bounded(batch: Mapping[str, Any]) -> Mapping[str, Any]:
        async with semaphore:
            return await _ask_batch(batch)

    logger.info(
        "[#%s] %s: приём сценария — батчей %s (%s), знаков %s, контекст %s зн.",
        getattr(project, "id", "?"),
        node_key,
        batches_total,
        plan.get("режим"),
        len(source),
        len(preface),
    )
    results = await asyncio.gather(
        *[_bounded(batch) for batch in batches], return_exceptions=True
    )
    ordered: dict[int, Mapping[str, Any]] = {}
    failed: list[tuple[Mapping[str, Any], BaseException]] = []
    for batch, result in zip(batches, results, strict=False):
        if isinstance(result, BaseException):
            failed.append((batch, result))
        else:
            ordered[int(batch.get("index") or 0)] = result
    if failed:
        # Один повтор для упавшего батча — последовательно, без параллели:
        # если дело в лимите/обрыве, повтор не конкурирует с соседями.
        logger.warning(
            "[#%s] %s: батчи с ошибкой: %s — повторяю по одному",
            getattr(project, "id", "?"),
            node_key,
            ", ".join(str(b.get("index")) for b, _ in failed),
        )
        for batch, first_error in failed:
            index = int(batch.get("index") or 0)
            try:
                ordered[index] = await _ask_batch(batch)
            except Exception as exc:  # noqa: BLE001 — показываем, какой батч упал
                raise RuntimeError(
                    f"#{getattr(project, 'id', '?')} {node_key}: батч {index} "
                    f"({batch.get('label')}): {exc} (первая ошибка: {first_error})"
                ) from exc
    payloads = [ordered[index] for index in sorted(ordered)]
    if len(payloads) != batches_total:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: получено батчей "
            f"{len(payloads)} из {batches_total}"
        )
    try:
        merged_scenes = intake.merge_intake_batches(payloads)
        artifact = intake.normalize_intake({"сцены": merged_scenes}, source)
    except ValueError as exc:
        raise RuntimeError(f"#{getattr(project, 'id', '?')} {node_key}: {exc}") from exc
    artifact["батчи"] = {
        "режим": plan.get("режим"),
        "всего": batches_total,
        "разбивка": [
            {
                "номер": int(batch.get("index") or 0),
                "метка": str(batch.get("label") or ""),
                "знаков": int(batch.get("знаков") or 0),
            }
            for batch in batches
        ],
    }

    raw_scenes: list[dict[str, Any]] = []
    for raw in artifact["сцены"].values():
        number = int(raw.get("номер") or 0)
        envelope = {
            "версия": artifact["версия"],
            "номер": number,
            "источник": {
                "сцена": raw.get("сцена") or "",
                "цитаты": list(raw.get("источник_фрагменты") or []),
            },
            "обстановка": raw.get("обстановка") or {},
            "начальное_состояние": raw.get("начальное_состояние") or [],
            "проёмы": raw.get("проёмы") or [],
            "биты": raw.get("биты") or [],
            "единицы": raw.get("единицы") or [],
            "нужно": raw.get("нужно") or {},
            "задачи": raw.get("задачи") or [],
            "после_сцены": raw.get("после_сцены") or [],
            "покрытие": artifact["покрытие"],
        }
        raw_scenes.append(
            {
                "номер": number,
                "сцена": raw.get("сцена") or "",
                "событие": raw.get("событие") or "",
                "место": raw.get("место") or "",
                "код_локации": raw.get("код_локации") or "",
                "персонажи": list(raw.get("персонажи") or []),
                "предметы": list(raw.get("предметы") or []),
                "примечание": raw.get("примечание") or "",
                "источник_фрагменты": list(raw.get("источник_фрагменты") or []),
                "логика_сцены": envelope,
            }
        )
    cells = await _ensure_scene_cells(session, project, raw_scenes, raw_scenes)
    artifact_path = _apply().save_artifact(project, node_key, "scene_logic.json", artifact)
    await session.commit()

    cov = artifact["покрытие"]
    char_codes: set[str] = set()
    item_codes: set[str] = set()
    loc_codes: set[str] = set()
    for raw in artifact["сцены"].values():
        need = raw.get("нужно") or {}
        char_codes.update(
            str(row.get("код") or "")
            for row in (need.get("персонажи") or [])
            if isinstance(row, Mapping) and row.get("код")
        )
        item_codes.update(
            str(row.get("код") or "")
            for row in (need.get("предметы") or [])
            if isinstance(row, Mapping) and row.get("код")
        )
        loc_codes.update(
            str(row.get("код") or "")
            for row in (need.get("места") or [])
            if isinstance(row, Mapping) and row.get("код")
        )
    return NodeResult(
        reply_text=(
            f"Логика-приём: сцен {cov['сцен']}, батчей {batches_total} "
            f"({plan.get('режим')}), кадров {cov['единиц']}, "
            f"битов {cov['битов']}; реплик: готово {cov['реплик_готово']}, "
            f"задача {cov['реплик_задача']}; нужно: персонажи {len(char_codes)}, "
            f"предметы {len(item_codes)}, места {len(loc_codes)}; "
            f"ячеек {len(cells)}"
        ),
        output_paths=[artifact_path],
    )


async def _run_dialogues_lf(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Диалоги по логике-приёму: готовый текст копируется, эмоции/задачи — LLM.

    Читает ``scene_logic.json`` своей ноды-приёма (по стрелке канваса или по
    виду ``intake``). Для каждой сцены:
    - готовые реплики (``режим: "готово"``) берутся дословно из логики,
      очищаются от тире/кавычек/ремарок и не отдаются модели на переписывание;
    - задачи (``режим: "задача"``) и пустые эмоции отдаются модели
      (``dialogues_lf.md``); она не имеет права менять готовый текст;
    - если речи в сцене нет — модель не зовётся, ``речь = {"тип":"нет"}``.
    Речь проходит ``validate_scene_speech`` через ``write_scene_attrs``.
    """
    from app.services.plan_cinema import scene_intake as intake

    logic_key = _canvas_kind_node(project, "intake", upstream_of=node_key) or "n_excel_gpt_pk_intake"
    artifact = _apply().read_artifact(project, logic_key, "scene_logic.json")
    if not isinstance(artifact, Mapping) or not isinstance(artifact.get("сцены"), Mapping):
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет scene_logic.json от "
            f"«{logic_key}» — сначала запусти «Логика: приём и каркас» и убедись, "
            "что она завершилась без ошибок"
        )
    scenes = artifact.get("сцены") or {}
    if not scenes:
        raise RuntimeError(f"#{getattr(project, 'id', '?')} {node_key}: в scene_logic.json нет сцен")

    master = _read_master(project, node_key, _BY_KIND["dialogues_lf"])
    frames = await _apply().load_scenes(session, project)
    by_number = {int(getattr(frame, "number", 0) or 0): frame for frame in frames}

    out_scenes: dict[str, dict[str, Any]] = {}
    total_units = 0
    total_ready = 0
    total_task = 0
    total_lines = 0
    llm_scenes = 0
    # Прогресс по сценам, которым реально нужен LLM: сцены только с готовыми
    # репликами модель не зовут, их не считаем в total. Раньше счётчик не
    # заводился вовсе — UI показывал 0% до конца ноды.
    from app.services.node_progress import accept_root as _accept_root
    from app.services.node_progress import begin_roots as _begin_roots

    llm_total = sum(
        1
        for scene in scenes.values()
        if isinstance(scene, Mapping)
        and intake.speech_units(scene)
        and intake.speech_needs_llm(scene)
    )
    if llm_total:
        _begin_roots(llm_total)
    for scene_no_key, scene in scenes.items():
        if not isinstance(scene, Mapping):
            continue
        no = int(scene.get("номер") or scene_no_key)
        speech_units = intake.speech_units(scene)
        total_units += len(speech_units)
        ready_units = [
            unit for unit in speech_units
            if str((unit.get("слова") or {}).get("режим") or "готово") == "готово"
        ]
        task_units = [
            unit for unit in speech_units
            if str((unit.get("слова") or {}).get("режим") or "готово") == "задача"
        ]
        total_ready += len(ready_units)
        total_task += len(task_units)

        llm_used = False
        llm_lines: dict[int, dict[str, Any]] | None = None
        if speech_units and intake.speech_needs_llm(scene):
            ctx = intake.speech_prompt_payload(scene)
            prompt = _render(
                master,
                СЦЕНА=str(scene.get("сцена") or ""),
                ПЕРСОНАЖИ=json.dumps(ctx.get("персонажи") or [], ensure_ascii=False, indent=2),
                РЕПЛИКИ=json.dumps(ctx.get("реплики") or [], ensure_ascii=False, indent=2),
            )
            reply = await _ask_json(
                project,
                node_key,
                prompt,
                f"Сцена {no}: верни реплики для всех кадров-реплик входа: "
                "готовым — эмоцию, задачам — текст и эмоцию.",
            )
            llm_lines = intake.normalize_speech_reply(reply)
            if not llm_lines and isinstance(reply.get("сцены"), Mapping):
                raw_scene = reply["сцены"].get(str(no)) or reply["сцены"].get(no)
                llm_lines = intake.normalize_speech_reply(raw_scene)
            llm_used = True
            llm_scenes += 1
        try:
            speech = intake.build_scene_speech(scene, llm_lines)
        except ValueError as exc:
            raise RuntimeError(f"#{getattr(project, 'id', '?')} {node_key}: {exc}") from exc
        total_lines += len(speech.get("реплики") or [])

        frame = by_number.get(no)
        if frame is None:
            raise RuntimeError(
                f"#{getattr(project, 'id', '?')} {node_key}: сцена {no} есть в логике, "
                "но её ячейки Frame нет — перезапусти «Логику: приём и каркас» "
                "и проверь, что она завершилась без ошибок"
            )
        try:
            await _apply().write_scene_attrs(
                session, project, str(frame.uuid), {"речь": speech}
            )
        except Exception as exc:
            raise RuntimeError(
                f"#{getattr(project, 'id', '?')} {node_key}: сцена {no}: речь не прошла "
                f"проверку: {exc}"
            ) from exc
        if llm_used:
            _accept_root(f"scene:{no}")
        out_scenes[str(no)] = {
            "номер": no,
            "речь": speech,
            "единиц_речи": len(speech_units),
            "режим_речи": "LLM: эмоции и задачи; готовый текст без изменений" if llm_used else "без LLM",
            "единицы": [
                {
                    "порядок": int(unit.get("порядок") or 0),
                    "кто": str((unit.get("слова") or {}).get("кто") or ""),
                    "режим": str((unit.get("слова") or {}).get("режим") or "готово"),
                }
                for unit in speech_units
            ],
        }
    await session.commit()

    output = {
        "версия": "dialogues-lf-1",
        "источник_логики": f"{logic_key}/scene_logic.json",
        "сцены": out_scenes,
        "покрытие": {
            "сцен": len(out_scenes),
            "реплик": total_lines,
            "единиц_речи": total_units,
            "готово": total_ready,
            "задача": total_task,
            "сцен_с_LLM": llm_scenes,
        },
    }
    artifact_path = _apply().save_artifact(project, node_key, "dialogues.json", output)
    return NodeResult(
        reply_text=(
            f"Диалоги: сцен {len(out_scenes)}, реплик {total_lines} "
            f"(готово {total_ready}, задача {total_task}); "
            f"LLM только для эмоций/задач: сцен {llm_scenes}; "
            "готовые слова не менялись"
        ),
        output_paths=[artifact_path],
    )


async def _run_scenes(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Сценарий → фрагменты по целым предложениям → единые пункты и сцены.

    Смысловые проверки отключены: принимается любой ответ, прошедший базовую
    проверку целостности (JSON-объект с массивами ``пункты`` и ``сцены``).
    Итоговые сцены и БД обновляются только после разбора всех частей.
    """
    from app.services.plan_cinema.scene_chunks import merge_chunk_replies
    from app.services.plan_cinema.semantic_node_batches import scene_replies

    split = _split()
    plan_text, input_kind = _source().read_node_input_text(project, node_key)
    if not plan_text:
        raise RuntimeError(f"{node_key}: вход пуст — резать нечего")
    master = _read_master(project, node_key, _BY_KIND["scenes"])
    replies = await scene_replies(project, node_key, master, plan_text)
    chunks = replies
    manifest = [{"chunk": index, "points": len(reply[0]), "scenes": len(reply[1])}
                for index, reply in enumerate(replies, 1)]
    points, scenes = merge_chunk_replies(replies)
    meta = getattr(project, "meta", None) or {}
    place_aliases = meta.get("plan_cinema_scene_place_aliases") or {}
    if isinstance(place_aliases, dict):
        for scene in scenes:
            place = str(scene.get("место") or "")
            head, sep, tail = place.partition(",")
            canonical = place_aliases.get(head.strip())
            if isinstance(canonical, str) and canonical.strip() and "," not in canonical:
                scene["место"] = canonical.strip() + sep + tail
    has_content = any(
        str(scene.get("сцена") or "").strip()
        or str(scene.get("событие") or "").strip()
        or scene.get("персонажи")
        for scene in scenes
    )
    if not points or not has_content:
        raise RuntimeError(
            f"{node_key}: пустой результат сцен — пунктов {len(points)}, сцен {len(scenes)}; "
            "ответ не сохранён, нужна перегенерация"
        )
    if not points or not scenes:
        logger.warning(
            "[#%s] %s: базовая целостность ответа пройдена, но пунктов %s, сцен %s "
            "— сохраняю как есть (смысловые проверки отключены)",
            getattr(project, "id", "?"),
            node_key,
            len(points),
            len(scenes),
        )
    numbered = split.format_plan_points(points)
    path = _apply().save_artifact(
        project, node_key, ARTIFACT_SCENES,
        {"пункты": [{"код": code, "текст": text} for code, text in points],
         "план_с_номерами": numbered, "сцены": scenes, "chunks": manifest,
         "place_aliases": place_aliases if isinstance(place_aliases, dict) else {}},
    )
    cells = await _ensure_scene_cells(session, project, scenes, scenes)
    remapped = await _map_scene_characters_to_codes(session, project)
    if remapped:
        await session.commit()
    return NodeResult(
        reply_text=(
            f"сцены по плану: вход {_INPUT_KIND_RU.get(input_kind, input_kind)} "
            f"{len(plan_text)} зн., фрагментов {len(chunks)}, пунктов {len(points)}, "
            f"сцен {len(scenes)}, ячеек {len(cells)}, проверка: базовая целостность ответа"
            + (f", кодов персонажей {remapped}" if remapped else "")
        ), output_paths=[path],
    )


# ── Приём сценария: Персонажи и Предметы по логике (ноды 3–4) ────────────────


def _fact_text(value: Any) -> str:
    """Значение факта из ``готово`` → строка (dict/list не теряем)."""
    if isinstance(value, Mapping):
        return "; ".join(
            f"{key}: {_fact_text(item)}"
            for key, item in value.items()
            if _fact_text(item)
        )
    if isinstance(value, (list, tuple)):
        return "; ".join(_fact_text(item) for item in value if _fact_text(item))
    return str(value or "").strip()


def _first_text(*values: Any) -> str:
    for value in values:
        text = _fact_text(value)
        if text:
            return text
    return ""


def _parse_logic_key(project: Any, node_key: str) -> str:
    key = _canvas_kind_node(project, "intake", upstream_of=node_key)
    return key or "n_excel_gpt_pk_intake"


def _logic_scenes_or_raise(project: Any, node_key: str) -> tuple[str, dict[str, Any]]:
    apply = _apply()
    logic_key = _parse_logic_key(project, node_key)
    artifact = apply.read_artifact(project, logic_key, "scene_logic.json")
    if not isinstance(artifact, Mapping) or not isinstance(artifact.get("сцены"), Mapping):
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет scene_logic.json от "
            f"«{logic_key}» — сначала запусти «Логика: приём и каркас»"
        )
    scenes = dict(artifact.get("сцены") or {})
    if not scenes:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: в scene_logic.json нет сцен"
        )
    return logic_key, scenes


_CLONE_LIKE_RE = re.compile(
    r"(?i)\b(клон|клоны|копия|копии|двойник|двойники|дубликат|дубликаты)\b"
)


def _is_clone_like(name: str, role: str = "") -> bool:
    """Клон/копия/двойник — не самостоятельный персонаж (правило P7)."""
    return bool(_CLONE_LIKE_RE.search(f"{name or ''} {role or ''}"))


def _collective_parts(name: str, known_names: set[str]) -> list[str]:
    """«Мадара Учиха и Сукуна» / «Мадара Учиха; Сукуна» → части, если обе — известные персонажи.

    В сценарии v2 (38 шотов) модель вернула коллективную запись через «;»:
    ``Мадара Учиха; Сукуна``. Раньше ловилось только « и », поэтому в каст
    попал пустой c06, которого нет среди реальных персонажей. Разделители:
    « и », «;», «,».
    """
    parts = [
        part.strip()
        for part in re.split(r"\s+и\s+|[;,]", name)
        if part.strip()
    ]
    if len(parts) < 2:
        return []
    if all(part.casefold() in known_names for part in parts):
        return parts
    return []


def _ready_buckets(ready: Mapping[str, Any]) -> tuple[list[str], list[str], list[str]]:
    """Готовые факты персонажа → (внешность, одежда, правила)."""
    look: list[str] = []
    clothes: list[str] = []
    rules: list[str] = []
    for key, raw in ready.items():
        value = _fact_text(raw)
        if not value:
            continue
        name = str(key)
        if name in ("одежда", "костюм", "доспех", "плащ"):
            clothes.append(value)
        elif name in (
            "условия", "способности", "оружие", "вооружение", "поражение",
            "исчезновение", "преображение", "появление", "конечное_состояние",
            "роль",
        ):
            rules.append(value)
        elif name == "имя":
            # Имя уже в отдельном поле карточки; не дублируем во внешности.
            continue
        else:
            look.append(value)
    return look, clothes, rules


def _ensure_ready_in_field(field: str, ready_values: Sequence[str]) -> str:
    """Дописать готовые факты, если модель их переписала/потеряла."""
    result = field.strip()
    for value in ready_values:
        if value and value not in result:
            result = f"{result} {value}".strip() if result else value
    return result


async def _run_cast_lf(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """3 · Персонажи по логике-приёму: готовое — дословно, недостающее — LLM."""
    apply = _apply()
    logic_key, scenes = _logic_scenes_or_raise(project, node_key)
    entries: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for scene_no in sorted(scenes, key=lambda key: int(scenes[key].get("номер") or key)):
        scene = scenes[scene_no]
        if not isinstance(scene, Mapping):
            continue
        no = int(scene.get("номер") or scene_no)
        for row in (scene.get("нужно") or {}).get("персонажи") or []:
            if not isinstance(row, Mapping):
                continue
            code = str(row.get("код") or "").strip()
            name = _first_text(row.get("имя"), row.get("name"))
            if not code:
                continue
            entry = entries.get(code)
            if entry is None:
                entry = {
                    "код": code,
                    "имя": name,
                    "роль": _fact_text(row.get("роль")),
                    "режим": str(row.get("режим") or "готово"),
                    "готово": {},
                    "задачи": [],
                    "сцены": [],
                    "источник": [],
                    "родитель": _fact_text(
                        _first_text(row.get("родитель"), row.get("parent"), row.get("основа"))
                    ),
                    "что_изменилось": _fact_text(
                        _first_text(
                            row.get("что_изменилось"),
                            row.get("изменение"),
                            row.get("признак"),
                        )
                    ),
                }
                entries[code] = entry
                order.append(code)
            entry["имя"] = entry["имя"] or name
            entry["роль"] = entry["роль"] or _fact_text(row.get("роль"))
            if not entry.get("родитель"):
                entry["родитель"] = _fact_text(
                    _first_text(row.get("родитель"), row.get("parent"), row.get("основа"))
                )
            if not entry.get("что_изменилось"):
                entry["что_изменилось"] = _fact_text(
                    _first_text(
                        row.get("что_изменилось"),
                        row.get("изменение"),
                        row.get("признак"),
                    )
                )
            mode = str(row.get("режим") or "готово")
            if ("задача" == mode) or (entry["режим"] == "задача"):
                entry["режим"] = "задача"
            elif ("частично" == mode or entry["режим"] == "частично"):
                entry["режим"] = "частично"
            for key, raw in (row.get("готово") or {}).items():
                value = _fact_text(raw)
                if value and key not in entry["готово"]:
                    entry["готово"][str(key)] = value
            task = _fact_text(row.get("задача"))
            if task and task not in entry["задачи"]:
                entry["задачи"].append(task)
            quote = _fact_text((row.get("источник") or {}).get("цитата"))
            if quote and quote not in entry["источник"]:
                entry["источник"].append(quote)
            if no not in entry["сцены"]:
                entry["сцены"].append(no)

    known_names = {entry["имя"].casefold() for entry in entries.values() if entry["имя"]}
    skipped: list[dict[str, Any]] = []
    kept: list[dict[str, Any]] = []
    for code in order:
        entry = entries[code]
        parts = _collective_parts(entry["имя"], known_names)
        if parts:
            skipped.append(
                {"код": code, "имя": entry["имя"], "почему": "коллективная запись из двух имён", "части": parts}
            )
            continue
        if _is_clone_like(entry["имя"], entry.get("роль") or ""):
            skipped.append(
                {
                    "код": code,
                    "имя": entry["имя"],
                    "почему": "клон/копия — не отдельный персонаж; используй код основы",
                }
            )
            continue
        kept.append(entry)
    if not kept:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: в логике нет пригодных персонажей"
        )

    source = str(getattr(project, "topic", None) or "").strip()
    if not source:
        source = "\n\n".join(str(scenes[key].get("сцена") or "") for key in sorted(scenes))
    brief = [
        {
            "код": entry["код"],
            "имя": entry["имя"],
            "роль": entry["роль"],
            "режим": entry["режим"],
            "готово": entry["готово"],
            "задача": "; ".join(entry["задачи"]),
            "источник": entry["источник"][:1],
            "сцены": entry["сцены"],
            "родитель": entry.get("родитель") or "",
            "что_изменилось": entry.get("что_изменилось") or "",
        }
        for entry in kept
    ]
    master = _read_master(project, node_key, _BY_KIND["cast_lf"])
    prompt = _render(
        master,
        ПЕРСОНАЖИ=json.dumps(brief, ensure_ascii=False, indent=2),
        СЦЕНАРИЙ=source,
    )
    reply = await _ask_json(
        project,
        node_key,
        prompt,
        "Собери карточки всех персонажей входа: готовые факты дословно, "
        "недостающее — минимально и с пометкой в «выведено».",
    )
    if not isinstance(reply, Mapping):
        raise RuntimeError(f"#{getattr(project, 'id', '?')} {node_key}: ответ не JSON-объект")
    raw_cards = reply.get("персонажи")
    if not isinstance(raw_cards, list):
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: ответ без списка «персонажи»"
        )
    by_code: dict[str, Mapping[str, Any]] = {}
    for raw in raw_cards:
        if isinstance(raw, Mapping):
            code = _first_text(raw.get("код"), raw.get("id"), raw.get("code"))
            if code:
                by_code[code] = raw
    for raw_skip in reply.get("пропустить") or []:
        if isinstance(raw_skip, Mapping):
            code = _first_text(raw_skip.get("код"), raw_skip.get("id"))
            if code and code not in {row["код"] for row in skipped}:
                skipped.append(
                    {
                        "код": code,
                        "имя": _first_text(raw_skip.get("имя"), raw_skip.get("name")),
                        "почему": _first_text(raw_skip.get("почему"), raw_skip.get("reason")) or "пропущено моделью",
                    }
                )

    db_cards: list[dict[str, Any]] = []
    artifact_cards: list[dict[str, Any]] = []
    inferred_total = 0
    for entry in kept:
        code = entry["код"]
        raw = by_code.get(code) or {}
        look_ready, clothes_ready, rules_ready = _ready_buckets(entry["готово"])
        inferred = [
            _fact_text(item) for item in (raw.get("выведено") or []) if _fact_text(item)
        ]
        look = _first_text(raw.get("внешность"), raw.get("look"))
        clothes = _first_text(raw.get("одежда"), raw.get("clothes"))
        char = _first_text(raw.get("характер"), raw.get("char"))
        rules = _first_text(raw.get("правила"), raw.get("rules"))
        voice = _first_text(raw.get("voice_prompt"), raw.get("голос"), raw.get("voice"))
        size = _first_text(raw.get("размер"), raw.get("size"))
        parent = _fact_text(entry.get("родитель"))
        if parent:
            # Дочерняя вариация: правила = ТОЛЬКО код основы (P7). По нему
            # characters_from_entities строит ref_ids и рисует вариацию с
            # референсом родителя; роль/способности сюда не дописываем.
            rules = parent
        else:
            # Базовая карточка не должна ссылаться на cNN: иначе
            # characters_from_entities примет её за вариацию и повесит
            # референс чужого персонажа. Коды из правил вычищаем.
            rules = re.sub(r"(?<![\w-])c\d{1,3}(?![\w-])", "", rules or "").strip(" ,;.-")
            rules = re.sub(r"\s{2,}", " ", rules).strip()
            if entry["роль"] and entry["роль"] not in rules:
                rules = f"{rules} Роль: {entry['роль']}." if rules else f"Роль: {entry['роль']}."
        if look_ready:
            look = _ensure_ready_in_field(look, look_ready)
        if clothes_ready:
            clothes = _ensure_ready_in_field(clothes, clothes_ready)
        if rules_ready and not parent:
            rules = _ensure_ready_in_field(rules, rules_ready)
        if not look and not clothes and not rules and entry["режим"] == "готово":
            # Готовых фактов нет, модель ничего не вернула — не выдумываем.
            look = ""
        if not look:
            inferred.append("внешность")
        if not char:
            inferred.append("характер")
        if not voice:
            inferred.append("голос")
        inferred = list(dict.fromkeys(item for item in inferred if item))
        inferred_total += len(inferred)
        db_cards.append(
            {
                "id": code,
                "имя": entry["имя"],
                "внешность": look,
                "одежда": clothes,
                "характер": char or "Не задан источником; уточняется в следующих нодах.",
                "правила": rules,
                "voice_prompt": voice or "Не задан источником.",
                "размер": size,
            }
        )
        artifact_cards.append(
            {
                "код": code,
                "имя": entry["имя"],
                "роль": entry["роль"],
                "режим": entry["режим"],
                "готово": entry["готово"],
                "задача": entry["задачи"],
                "сцены": entry["сцены"],
                "источник": entry["источник"],
                "родитель": parent,
                "что_изменилось": _fact_text(entry.get("что_изменилось")) if parent else "",
                "карточка": {
                    "внешность": look,
                    "одежда": clothes,
                    "характер": char or "Не задан источником; уточняется в следующих нодах.",
                    "правила": rules,
                    "голос": voice or "Не задан источником.",
                    "размер": size,
                },
                "выведено": inferred,
            }
        )

    duplicate_problems = _gates().cast_duplicate_problems(db_cards)
    if duplicate_problems:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: R-CAST-DUP fail — "
            f"{json.dumps(duplicate_problems[:8], ensure_ascii=False)}"
        )
    written = await apply.write_entities(session, project, characters=db_cards)
    archived = await apply.archive_characters_not_in(
        session, project, {card["код"] for card in artifact_cards}
    )
    artifact = {
        "версия": "cast-lf-1",
        "источник": f"{logic_key}:scene_logic.json",
        "персонажи": artifact_cards,
        "пропущено": skipped,
    }
    path = apply.save_artifact(project, node_key, "cast.json", artifact)
    await session.commit()
    ready_n = sum(1 for card in artifact_cards if card["режим"] == "готово")
    partial_n = sum(1 for card in artifact_cards if card["режим"] == "частично")
    task_n = sum(1 for card in artifact_cards if card["режим"] == "задача")
    skip_note = f"; пропущено {len(skipped)}" if skipped else ""
    return NodeResult(
        reply_text=(
            f"Персонажи: записано {written.get('characters', len(db_cards))} "
            f"(готово {ready_n}, частично {partial_n}, задача {task_n}){skip_note}; "
            f"в архиве {archived}; выведенных деталей {inferred_total}; "
            f"коды: {', '.join(card['код'] for card in artifact_cards)}"
        ),
        output_paths=[path],
    )


_ITEM_MIXED_LABEL_RE = re.compile(
    r"(?i)^\s*(принадлежность|владелец|состояние в сцене|использование|звуковое действие|"
    r"ограничение|исходное положение|положение|расположение|назначение|звук|"
    r"применение|роль в сцене)\s*:"
)
_ITEM_CHAR_MIX_RE = re.compile(
    r"(?i)(мадара|сукуна|старуха|владелец|принадлеж|руки\s+(?:мадар|сукун|старух)|"
    r"держит|сжимает|извлекает|опирается|наносит удар|в кадре|в сцене)"
)


def _clean_item_description(text: str) -> str:
    """Убрать из описания предмета служебные сведения о владельце/сцене.

    Модель и готовые факты логики иногда приносят «Принадлежность: Мадара»,
    «Состояние в сцене: ...», «Использование: ...». Это не свойство предмета:
    карточка предмета должна описывать только его самого (форма, материал,
    цвет, размер, состояние), иначе персонаж/локация смешиваются с предметом.
    """
    raw = _fact_text(text)
    if not raw:
        return ""
    out: list[str] = []
    for chunk in re.split(r"(?<=[.!?])\s+", raw):
        piece = chunk.strip()
        if not piece:
            continue
        if _ITEM_MIXED_LABEL_RE.match(piece):
            continue
        # Внутри одного предложения через «;» тоже могут быть служебные хвосты
        # и сведения о персонаже/его руках — их выкидываем посегментно.
        subparts = [p.strip() for p in re.split(r"\s*;\s*", piece) if p.strip()]
        kept = [
            p
            for p in subparts
            if not _ITEM_MIXED_LABEL_RE.match(p)
            and not _ITEM_CHAR_MIX_RE.search(p)
        ]
        if kept:
            out.append("; ".join(kept))
    cleaned = " ".join(out).strip()
    return cleaned or raw


def _item_source_map(scenes: Mapping[str, Any]) -> dict[str, list[int]]:
    """Код предмета → сцены, где он есть в ``нужно.предметы``."""
    out: dict[str, list[int]] = {}
    for key in sorted(scenes, key=lambda k: int(scenes[k].get("номер") or k)):
        scene = scenes[key]
        if not isinstance(scene, Mapping):
            continue
        no = int(scene.get("номер") or key)
        for row in (scene.get("нужно") or {}).get("предметы") or []:
            if isinstance(row, Mapping):
                code = str(row.get("код") or "").strip()
                if code:
                    out.setdefault(code, [])
                    if no not in out[code]:
                        out[code].append(no)
    return out


async def _run_items_lf(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """4 · Предметы по логике-приёму: готовое — дословно, недостающее — LLM."""
    apply = _apply()
    logic_key, scenes = _logic_scenes_or_raise(project, node_key)
    entries: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    skipped: list[dict[str, Any]] = []
    for scene_no in sorted(scenes, key=lambda key: int(scenes[key].get("номер") or key)):
        scene = scenes[scene_no]
        if not isinstance(scene, Mapping):
            continue
        no = int(scene.get("номер") or scene_no)
        for row in (scene.get("нужно") or {}).get("предметы") or []:
            if not isinstance(row, Mapping):
                continue
            code = str(row.get("код") or "").strip()
            name = _first_text(row.get("название"), row.get("name"), row.get("имя"))
            if not code:
                continue
            if not name or re.fullmatch(r"p\d+", name):
                skipped.append(
                    {"код": code, "название": name or "—", "сцены": [no], "почему": "название — код без имени"}
                )
                continue
            entry = entries.get(code)
            if entry is None:
                entry = {
                    "код": code,
                    "название": name,
                    "режим": str(row.get("режим") or "готово"),
                    "готово": {},
                    "задачи": [],
                    "источник": [],
                    "сцены": [],
                }
                entries[code] = entry
                order.append(code)
            mode = str(row.get("режим") or "готово")
            if "задача" == mode or entry["режим"] == "задача":
                entry["режим"] = "задача"
            elif "частично" == mode or entry["режим"] == "частично":
                entry["режим"] = "частично"
            for key, raw in (row.get("готово") or {}).items():
                value = _fact_text(raw)
                if value and key not in entry["готово"]:
                    entry["готово"][str(key)] = value
            task = _fact_text(row.get("задача"))
            if task and task not in entry["задачи"]:
                entry["задачи"].append(task)
            quote = _fact_text((row.get("источник") or {}).get("цитата"))
            if quote and quote not in entry["источник"]:
                entry["источник"].append(quote)
            if no not in entry["сцены"]:
                entry["сцены"].append(no)

    if not entries:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: в логике нет пригодных предметов"
        )
    # Одинаковые названия с разным регистром — один предмет: оставляем первый код,
    # остальные коды считаем дублями и не плодим карточки.
    seen_names: dict[str, str] = {}
    for code in order:
        key = entries[code]["название"].casefold()
        if key in seen_names:
            skipped.append(
                {
                    "код": code,
                    "название": entries[code]["название"],
                    "сцены": entries[code]["сцены"],
                    "почему": f"дубль названия ({seen_names[key]})",
                }
            )
        else:
            seen_names[key] = code

    source = str(getattr(project, "topic", None) or "").strip()
    if not source:
        source = "\n\n".join(str(scenes[key].get("сцена") or "") for key in sorted(scenes))
    brief = [
        {
            "код": entries[code]["код"],
            "название": entries[code]["название"],
            "режим": entries[code]["режим"],
            "готово": entries[code]["готово"],
            "задача": "; ".join(entries[code]["задачи"]),
            "источник": entries[code]["источник"][:1],
            "сцены": entries[code]["сцены"],
        }
        for code in order
        if code in seen_names.values()
    ]
    master = _read_master(project, node_key, _BY_KIND["items_lf"])
    prompt = _render(
        master,
        ПРЕДМЕТЫ=json.dumps(brief, ensure_ascii=False, indent=2),
        СЦЕНАРИЙ=source,
    )
    reply = await _ask_json(
        project,
        node_key,
        prompt,
        "Опиши все пригодные предметы входа: готовые факты дословно, "
        "недостающее — минимально и с пометкой в «выведено».",
    )
    if not isinstance(reply, Mapping):
        raise RuntimeError(f"#{getattr(project, 'id', '?')} {node_key}: ответ не JSON-объект")
    raw_items = reply.get("предметы")
    if raw_items is None:
        raw_items = reply.get("items")
    if not isinstance(raw_items, list):
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: ответ без списка «предметы»"
        )
    by_code: dict[str, Mapping[str, Any]] = {}
    by_name: dict[str, Mapping[str, Any]] = {}
    for raw in raw_items:
        if not isinstance(raw, Mapping):
            continue
        code = _first_text(raw.get("код"), raw.get("id"), raw.get("code"))
        name = _first_text(raw.get("название"), raw.get("name"))
        if code:
            by_code[code] = raw
        if name:
            by_name[name.casefold()] = raw
    # Модель по новым правилам отбора сама исключает части локаций/персонажей
    # и фоновые вещи: такие коды приходят в «пропустить». Их нельзя молча
    # записывать в Entity(prop) с заглушкой — иначе отбор промта не работает.
    skip_codes: set[str] = {row["код"] for row in skipped if row.get("код")}
    skip_names: set[str] = {
        str(row.get("название") or "").casefold() for row in skipped if row.get("название")
    }
    for raw_skip in reply.get("пропустить") or []:
        if not isinstance(raw_skip, Mapping):
            continue
        code = _first_text(raw_skip.get("код"), raw_skip.get("id"))
        name = _first_text(raw_skip.get("название"), raw_skip.get("name"))
        reason = _first_text(raw_skip.get("почему"), raw_skip.get("reason")) or "пропущено моделью"
        if code:
            skip_codes.add(code)
        if name:
            skip_names.add(name.casefold())
        if code and code not in {row["код"] for row in skipped}:
            skipped.append(
                {
                    "код": code,
                    "название": name,
                    "сцены": entries.get(code, {}).get("сцены", []),
                    "почему": reason,
                }
            )
        elif name and not code:
            # Модель назвала причину без кода — находим код по названию.
            matched = [c for c in order if entries[c]["название"].casefold() == name.casefold()]
            for code_match in matched:
                skip_codes.add(code_match)
                if code_match not in {row["код"] for row in skipped}:
                    skipped.append(
                        {
                            "код": code_match,
                            "название": name,
                            "сцены": entries[code_match]["сцены"],
                            "почему": reason,
                        }
                    )

    candidates = [
        code
        for code in order
        if code in seen_names.values()
        and code not in skip_codes
        and entries[code]["название"].casefold() not in skip_names
    ]
    cards: list[dict[str, Any]] = []
    artifact_items: list[dict[str, Any]] = []
    inferred_total = 0
    for code in candidates:
        entry = entries[code]
        raw = by_code.get(code) or by_name.get(entry["название"].casefold())
        if raw is None:
            skipped.append(
                {
                    "код": code,
                    "название": entry["название"],
                    "сцены": entry["сцены"],
                    "почему": "модель не вернула описание (отсеяно по правилам отбора)",
                }
            )
            continue
        # В описание предмета переносим только физические свойства. Служебные
        # готовые факты (владелец, сцена, использование, звук, ограничение)
        # относятся к логике/кадрам и не должны смешиваться с предметом.
        _ready_ok = {
            "тип", "материал", "форма", "размер", "размеры", "цвет", "внешний_вид",
            "внешность", "конструкция", "устройство", "детали", "описание", "покрытие",
            "отделка", "клинок", "рукоять", "гарда", "навершие", "крепление", "состояние",
            "положение", "исходное_положение",
        }
        _scene_words = re.compile(
            r"(?i)(мадара|сукуна|старуха|руке|руках|кадр|сцен|извлека|удар|опор|бой|держ|сжима|взмах)"
        )
        ready_values: list[str] = []
        for key, value in (entry["готово"] or {}).items():
            key_norm = str(key or "").strip().casefold().replace(" ", "_")
            if key_norm not in _ready_ok:
                continue
            text_value = _fact_text(value)
            if not text_value:
                continue
            if key_norm == "состояние" and _scene_words.search(text_value):
                continue
            if _ITEM_CHAR_MIX_RE.search(text_value):
                continue
            ready_values.append(text_value)
        description = _first_text(raw.get("описание"), raw.get("description"), raw.get("внешность"))
        if ready_values:
            description = _ensure_ready_in_field(description, ready_values)
        description = _clean_item_description(description)
        if not description:
            skipped.append(
                {
                    "код": code,
                    "название": entry["название"],
                    "сцены": entry["сцены"],
                    "почему": "модель вернула пустое описание",
                }
            )
            continue
        inferred = [
            _fact_text(item) for item in (raw.get("выведено") or []) if _fact_text(item)
        ]
        inferred_total += len(inferred)
        new_code = f"p{len(cards) + 1:02d}"
        cards.append(
            {
                "название": entry["название"],
                "описание": description,
                "кадры": [f"сцена {no}" for no in entry["сцены"]],
            }
        )
        artifact_items.append(
            {
                "код": new_code,
                "исходный_код": code,
                "название": entry["название"],
                "описание": description,
                "режим": entry["режим"],
                "сцены": entry["сцены"],
                "готово": entry["готово"],
                "задача": entry["задачи"],
                "источник": entry["источник"],
                "выведено": inferred,
            }
        )

    if not cards:
        reasons = "; ".join(
            f"{row['код']} {row.get('название') or ''}: {row.get('почему')}".strip()
            for row in skipped[:8]
        )
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: после отбора не осталось "
            f"предметов (пропущено {len(skipped)}: {reasons or '—'}). "
            "Если предметы нужны, уточни правила отбора в промте items_lf."
        )
    written = await apply.upsert_items(session, project, cards)
    artifact = {
        "версия": "items-lf-1",
        "источник": f"{logic_key}:scene_logic.json",
        "предметы": artifact_items,
        "пропущено": skipped,
        "item_descriptions": list(getattr(project, "item_descriptions", None) or []),
    }
    path = apply.save_artifact(project, node_key, "items.json", artifact)
    await session.commit()
    skip_note = f"; пропущено {len(skipped)}" if skipped else ""
    return NodeResult(
        reply_text=(
            f"Предметы: записано {written}{skip_note}; "
            f"выведенных деталей {inferred_total}; "
            f"коды p01…p{len(artifact_items):02d}: "
            + ", ".join(item["название"] for item in artifact_items[:8])
            + (" …" if len(artifact_items) > 8 else "")
        ),
        output_paths=[path],
    )


async def _run_cast_tasks(
    session: Any, project: Any, *, node_key: str, tasks: list[dict[str, Any]]
) -> NodeResult:
    """Исполнить задания «Персонажей», сохранив существующий реестр.

    Структурные задания (новая карточка или привязка существующего кода к
    сцене) применяются детерминированно внутри профильной ноды. Это не
    подмена «Персонажей»: нода читает свои задания и меняет только их часть;
    остальные карточки и составы сцен остаются как были.
    """
    from sqlalchemy import select

    from app.models import Entity

    apply = _apply()
    registry = _registry_list(await apply.load_characters(session, project))
    by_code = {str(card.get("id") or ""): card for card in registry}
    active_names = {
        _name_key(str(card.get("имя") or "")): str(card.get("id") or "")
        for card in registry
    }
    rows = list(
        (
            await session.execute(
                select(Entity).where(
                    Entity.project_id == project.id, Entity.type == "character"
                )
            )
        ).scalars()
    )
    next_number = max((_character_code_number(str(row.code or "")) for row in rows), default=0) + 1
    frames = {int(frame.number): frame for frame in await apply.load_scenes(session, project)}
    scene_add: dict[int, list[str]] = {}
    created: list[dict[str, Any]] = []
    mapped_codes: set[str] = set()
    skipped: list[dict[str, Any]] = []

    for task in tasks:
        raw = task.get("character")
        if isinstance(raw, Mapping):
            name = _integrity_text(raw.get("имя"))
            rules = _integrity_text(raw.get("правила"))
            look = _integrity_text(raw.get("внешность"))
            clothes = _integrity_text(raw.get("одежда"))
            character = _integrity_text(raw.get("характер") or raw.get("роль"))
            voice = _integrity_text(raw.get("голос") or raw.get("voice_prompt"))
            size = _integrity_text(raw.get("размер") or raw.get("size"))
            if not name or not look:
                skipped.append({"задание": task.get("id"), "причина": "пустое имя/внешность"})
                continue
            if rules:
                base = by_code.get(rules)
                if not base:
                    skipped.append({"задание": task.get("id"), "причина": f"нет основы {rules}"})
                    continue
                if "(вариация" not in name:
                    name = f"{name} (вариация {rules})"
                if not voice:
                    voice = str(base.get("voice_prompt") or "")
                if not size:
                    size = str(base.get("размер") or base.get("size") or "")
                if not character:
                    character = str(base.get("характер") or "Не задан")
            key = _name_key(name)
            if key in active_names:
                # Идемпотентность: задание уже исполнялось или карточка есть.
                code = active_names[key]
                by_code[code] = by_code.get(code) or {"id": code, "имя": name}
                created_code = code
            else:
                code = f"c{next_number:02d}"
                next_number += 1
                card = {
                    "id": code,
                    "имя": name,
                    "внешность": look,
                    "одежда": clothes or "Не уточнена во входных данных.",
                    "характер": character or "Не задан",
                    "правила": rules,
                    "voice_prompt": voice,
                    "размер": size,
                }
                await apply.write_entities(session, project, characters=[card])
                by_code[code] = card
                active_names[key] = code
                created.append(card)
                created_code = code
            for number in task.get("scenes") or []:
                if isinstance(number, int) and number in frames:
                    codes = scene_add.setdefault(number, [])
                    if created_code not in codes:
                        codes.append(created_code)

        map_chars = task.get("map_characters")
        number = task.get("scene")
        if isinstance(map_chars, list) and isinstance(number, int) and number in frames:
            codes = scene_add.setdefault(number, [])
            for raw_code in map_chars:
                code = str(raw_code)
                if code in by_code and code not in codes:
                    codes.append(code)
                    mapped_codes.add(code)

    affected: list[int] = []
    for number, additions in scene_add.items():
        frame = frames[number]
        attrs = dict(getattr(frame, "attrs", None) or {})
        current = [str(code) for code in (attrs.get("персонажи") or [])]
        merged = list(dict.fromkeys(current + additions))
        if merged == current:
            continue
        attrs["персонажи"] = merged
        attrs["персонажи_из_сцен"] = True
        await apply.write_scene_attrs(session, project, str(frame.uuid), attrs)
        affected.append(number)

    reply = (
        f"Персонажи по заданиям: новых карточек {len(created)}, "
        f"привязок/кодов {len(mapped_codes) + len(created)}, "
        f"сцен изменено {len(affected)}, пропущено {len(skipped)}; "
        "существующий реестр сохранён"
    )
    logger.info("[#%s] %s: %s", getattr(project, "id", "?"), node_key, reply)
    return NodeResult(reply_text=reply)


async def _run_cast(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Шаг 2: сцены + план → реестр ``Entity(type="character")``; гейт R-CAST-DUP."""
    gates = _gates()
    data = _require_scenes_artifact(project)
    master = _read_master(project, node_key, _BY_KIND["cast"])
    from app.services.plan_cinema import node_tasks
    from app.services.plan_cinema.semantic_node_batches import cast_payload_full

    task_mode = bool(node_tasks.pending(project, "cast"))
    if task_mode:
        cast_tasks = node_tasks.pending(project, "cast")
        if any(task.get("character") or task.get("map_characters") for task in cast_tasks):
            return await _run_cast_tasks(
                session, project, node_key=node_key, tasks=cast_tasks
            )
    current_codes: set[str] = set()
    current_scene_codes: dict[int, list[str]] = {}
    if task_mode:
        # Задания на изменение не должны превращаться в полный wipe: текущий
        # реестр и уже собранные составы сцен сохраняем, ответ модели только
        # добавляет/обновляет затронутые карточки.
        current = await _apply().load_characters(session, project)
        current_codes = {str(code) for code in current}
        for frame in await _apply().load_scenes(session, project):
            attrs = dict(getattr(frame, "attrs", None) or {})
            codes = [str(code) for code in (attrs.get("персонажи") or [])]
            if codes:
                current_scene_codes[int(frame.number)] = codes

    payload = await cast_payload_full(project, node_key, master, data)
    characters = payload.get("персонажи")
    if not isinstance(characters, list) or not characters:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: ответ без списка «персонажи»"
        )
    problems = gates.cast_duplicate_problems(characters)
    if problems:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: R-CAST-DUP fail — "
            f"{json.dumps(problems[:8], ensure_ascii=False)}"
        )
    result = await _apply().write_entities(session, project, characters=characters)
    # Старый реестр остаётся в базе активным после смены сценария: люди
    # прошлого ролика (c12…) попадали в промты «Диалогов» и «Шотов» наравне
    # с новыми. Всё, чего нет в этом ответе, уводим в архив.
    new_codes = {
        str(item.get("id") or "").strip()
        for item in characters
        if isinstance(item, dict)
    }
    if task_mode:
        new_codes |= current_codes
    archived = await _apply().archive_characters_not_in(session, project, new_codes)
    # Реестр построен: «Сцены» пишут персонажей именами (кодов на том шаге ещё
    # нет, каркас удалён), а «Диалоги»/«Шоты» ждут коды c0N. Заменяем имена на
    # коды прямо в attrs сцен — иначе гейт R-DLG-SPEAKER и карточки кадров
    # видят людей без кодов.
    # Сначала привязка, которую модель дала сама («кто в какой сцене»), —
    # она читает текст сцены целиком и знает вариации. Текстовый разбор ниже
    # остаётся запасным путём: он не различает падежи и роли.
    scene_roles = payload.get("сцены")
    mapped = 0
    if isinstance(scene_roles, list) and scene_roles:
        mapped = await _apply_scene_roles_from_reply(session, project, scene_roles)
    mapped += await _map_scene_characters_to_codes(session, project)
    if task_mode and current_scene_codes:
        apply = _apply()
        for frame in await apply.load_scenes(session, project):
            number = int(frame.number)
            preserved = current_scene_codes.get(number)
            if not preserved:
                continue
            attrs = dict(getattr(frame, "attrs", None) or {})
            merged = list(dict.fromkeys(
                [str(code) for code in preserved] + [str(code) for code in (attrs.get("персонажи") or [])]
            ))
            if merged != [str(code) for code in (attrs.get("персонажи") or [])]:
                attrs["персонажи"] = merged
                attrs["персонажи_из_сцен"] = True
                await apply.write_scene_attrs(session, project, str(frame.uuid), attrs)
    return NodeResult(
        reply_text=(
            f"персонажи: {len(characters)} записей, записано "
            f"{result.get('characters', 0)}, в архиве {archived}, "
            f"кодов в сценах {mapped}, R-CAST-DUP pass"
        )
    )


def _scene_item_frames(data: Mapping[str, Any]) -> dict[str, list[str]]:
    """Название предмета → сцены, где он перечислен в поле ``предметы``."""
    out: dict[str, list[str]] = {}
    for scene in data.get("сцены") or []:
        if not isinstance(scene, Mapping):
            continue
        number = str(scene.get("номер") or "").strip()
        label = f"сцена {number}" if number else "сцена"
        for raw in scene.get("предметы") or []:
            name = (
                str(
                    raw.get("название")
                    or raw.get("name")
                    or raw.get("предмет")
                    or ""
                ).strip()
                if isinstance(raw, Mapping)
                else str(raw or "").strip()
            )
            if not name:
                continue
            bucket = out.setdefault(name.casefold(), [])
            if label not in bucket:
                bucket.append(label)
    return out


async def _run_items_tasks(
    session: Any, project: Any, *, node_key: str, tasks: list[dict[str, Any]]
) -> NodeResult:
    """Исполнить задания «Предметов», сохранив существующий реестр p01…"""
    from sqlalchemy import select

    from app.models import Entity
    from app.services.db_v2 import entity_is_archived

    apply = _apply()
    rows = list(
        (
            await session.execute(
                select(Entity).where(
                    Entity.project_id == project.id,
                    Entity.type.in_(["prop", "item"]),
                )
            )
        ).scalars()
    )
    existing = _integrity_item_registry([row for row in rows if not entity_is_archived(row)])
    known = {str(row.get("название") or "").casefold() for row in existing}
    added: list[dict[str, Any]] = []
    skipped: list[str] = []
    for task in tasks:
        raw = task.get("item")
        if not isinstance(raw, Mapping):
            continue
        name = _integrity_text(raw.get("название") or raw.get("name"))
        description = _integrity_text(raw.get("описание") or raw.get("description"))
        if not name or not description:
            skipped.append(str(task.get("id") or "?"))
            continue
        if name.casefold() in known:
            continue
        frames = [str(frame) for frame in (raw.get("кадры") or []) if str(frame).strip()]
        existing.append(
            {
                "название": name,
                "описание": description,
                "кадры": frames,
            }
        )
        known.add(name.casefold())
        added.append({"название": name, "описание": description, "кадры": frames})
    if added:
        await apply.upsert_items(session, project, existing)
    reply = (
        f"Предметы по заданиям: новых {len(added)}, пропущено {len(skipped)}; "
        f"старых сохранено {len(existing) - len(added)}"
    )
    logger.info("[#%s] %s: %s", getattr(project, "id", "?"), node_key, reply)
    return NodeResult(reply_text=reply)


async def _run_items(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Шаг «Предметы»: план + сцены → описания предметов для генерации картинок.

    Ответ модели — ``{"предметы": [{"название", "описание", "кадры"}]}``.
    Нода пишет ``project.item_descriptions`` в порядке ответа (первый предмет =
    ``predmet1``) и реестр ``Entity(type="prop", code="p01"…)``. Генерация
    картинок «Предметы» читает именно этот список.
    """
    from app.services.plan_cinema import node_tasks

    tasks = node_tasks.pending(project, "items")
    if any(task.get("item") for task in tasks):
        return await _run_items_tasks(session, project, node_key=node_key, tasks=tasks)
    data = _require_scenes_artifact(project)
    master = _read_master(project, node_key, _BY_KIND["items"])
    prompt = _render(
        master,
        ПЛАН_С_НОМЕРАМИ=str(data.get("план_с_номерами") or ""),
        СЦЕНЫ=_json(data.get("сцены") or []),
    )
    payload = await _ask_json(
        project,
        node_key,
        prompt,
        "Весь выход «Сцен по плану» целиком: все сцены, пункты и план. "
        "Верни все уникальные предметы входа с описаниями и кадрами появления.",
    )
    raw_items = payload.get("предметы")
    if raw_items is None:
        raw_items = payload.get("items")
    if not isinstance(raw_items, list):
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: ответ без списка «предметы»"
        )
    scene_frames = _scene_item_frames(data)
    if scene_frames and not raw_items:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: ответ без предметов, "
            f"хотя в сценах их {len(scene_frames)}"
        )

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in raw_items:
        if not isinstance(raw, Mapping):
            continue
        name = str(
            raw.get("название") or raw.get("name") or raw.get("предмет") or ""
        ).strip()
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        description = str(
            raw.get("описание")
            or raw.get("description")
            or raw.get("внешность")
            or raw.get("look")
            or ""
        ).strip()
        if not description:
            raise RuntimeError(
                f"#{getattr(project, 'id', '?')} {node_key}: у предмета {name!r} "
                "пустое описание"
            )
        raw_frames = raw.get("кадры") or raw.get("frames") or []
        if isinstance(raw_frames, str):
            raw_frames = re.split(r"[,;\n]", raw_frames)
        if not isinstance(raw_frames, (list, tuple)):
            raw_frames = []
        frames = [str(value).strip() for value in raw_frames if str(value).strip()]
        frames = list(
            dict.fromkeys([*frames, *(scene_frames.get(key) or [])])
        )
        items.append(
            {"название": name, "описание": description, "кадры": frames}
        )

    if not items:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: ответ без пригодных предметов"
        )
    written = await _apply().upsert_items(session, project, items)
    logger.info(
        "[#%s] %s: предметов %s, описаний %s",
        getattr(project, "id", "?"),
        node_key,
        written,
        len(project.item_descriptions or []),
    )
    return NodeResult(
        reply_text=(
            f"предметы: {len(items)} записей, описаний {len(items)}, "
            f"в Entity(prop) {written}; порядок = predmet1..{len(items)}"
        )
    )


#: Синонимы полей реплики: модель иногда пишет латиницей/по-английски.
_REPLICA_ALIASES = {
    "text": "текст",
    "line": "текст",
    "who": "кто",
    "speaker": "кто",
    "emotion": "эмоция",
    "tone": "эмоция",
}
#: Синонимы типа речи.
_SPEECH_TYPE_ALIASES = {
    "no": "нет",
    "none": "нет",
    "monologue": "монолог",
    "dialogue": "диалог",
}


def _normalize_speech_payload(payload: Any) -> dict[str, Any]:
    """``речь`` из ответа модели → контрактные поля.

    Гейт ``R-DLG-FORM`` строгий: лишнее поле — брак. Но ответы приходят с
    ``text``/``who`` вместо ``текст``/``кто``, и шаг падал на формальности,
    хотя диалог верный. Переводим синонимы до гейта, не ослабляя контракт:
    неизвестное поле по-прежнему остаётся и будет поймано.
    """
    raw = payload if isinstance(payload, Mapping) else {}
    speech: dict[str, Any] = {
        "тип": str(raw.get("тип") or raw.get("type") or "").strip(),
        "реплики": [],
    }
    kind = speech["тип"].casefold()
    if kind in _SPEECH_TYPE_ALIASES:
        speech["тип"] = _SPEECH_TYPE_ALIASES[kind]
    replicas = raw.get("реплики")
    if not isinstance(replicas, list):
        replicas = raw.get("replicas") if isinstance(raw.get("replicas"), list) else []
    for replica in replicas:
        if not isinstance(replica, Mapping):
            speech["реплики"].append(replica)
            continue
        item: dict[str, Any] = {}
        for key, value in replica.items():
            name = str(key).strip()
            item[_REPLICA_ALIASES.get(name.casefold(), name)] = value
        speech["реплики"].append(item)
    return speech


def _name_key(value: Any) -> str:
    """Ключ сравнения имён: нижний регистр, без знаков, лишних пробелов."""
    text = re.sub(r"[^0-9a-zа-яё]+", " ", str(value or "").lower())
    return " ".join(text.split())


async def _map_scene_characters_to_codes(session: Any, project: Any) -> int:
    """Имена персонажей в ``Frame.attrs["персонажи"]`` → коды реестра.

    Совпадение точное по нормализованному имени, затем по вхождению одного в
    другое (в плане пишут «комиссар Маркес Джодокус», в сцене — «комиссар»).
    Неизвестное имя не выдумывает код: оно просто выпадает из списка.

    С шага «Сцены» карточка сцены больше не содержит поля ``персонажи`` (его
    собирают следующие ноды), поэтому для пустого списка имена ищем прямо в
    тексте сцены: «Император» → ``c01``. Иначе «Диалоги» и «Шоты» остаются без
    привязки людей к сцене.
    """
    apply = _apply()
    registry = await apply.load_characters(session, project)
    by_name: dict[str, str] = {}
    for code, item in registry.items():
        key = _name_key(item.get("имя") or item.get("name"))
        if key:
            by_name.setdefault(key, str(code))
    if not by_name:
        return 0
    keys = list(by_name)
    #: Ключи поиска по тексту сцены. Берём все слова имени до запятой: в
    #: сцене пишут «Дорн», а в реестре «Рогал Дорн, участник ударной группы».
    #: Слово, которое встречается у двух карточек («командир»), пропускаем:
    #: иначе оно приписывало сцене чужих людей. Вариации («Хорус — ранен») не
    #: ищем: у них то же имя, что у основы.
    variations = {
        str(code)
        for code, item in registry.items()
        if _is_variation_card(item)
    }
    candidates: dict[str, set[str]] = {}
    for key, code in by_name.items():
        if code in variations:
            continue
        head = key.split(",")[0].strip()
        for word in head.split(" "):
            if len(word) >= 4:
                candidates.setdefault(word, set()).add(code)
    text_keys: list[tuple[str, str]] = [
        (word, next(iter(codes)))
        for word, codes in candidates.items()
        if len(codes) == 1
    ]
    mapped = 0
    for frame in await apply.load_scenes(session, project):
        attrs = dict(frame.attrs) if isinstance(frame.attrs, dict) else {}
        names = attrs.get("персонажи")
        # Привязку от самой модели не перебиваем: она видела текст сцены.
        if (attrs.get("персонажи_из_сцен") and isinstance(names, list)
                and all(isinstance(code, str) and re.fullmatch(r"c\d{2,}", code) for code in names)):
            continue
        # Коды, выведенные из текста раньше, пересчитываем: после правки
        # реестра в них могли попасть вариации и лишние люди. Признак такой
        # привязки — список из одних кодов `c0N` без пометки.
        all_codes = (
            isinstance(names, list)
            and bool(names)
            and all(re.fullmatch(r"c\d{2,}", str(item or "").strip()) for item in names)
        )
        derive_from_text = (
            bool(attrs.get("персонажи_из_текста"))
            or not (isinstance(names, list) and names)
        )
        has_names = not derive_from_text and isinstance(names, list) and bool(names)
        codes: list[str] = []
        if has_names:
            for raw in names:
                text = str(raw or "").strip()
                if not text:
                    continue
                if re.fullmatch(r"c\d{2,}", text):
                    codes.append(text)
                    continue
                key = _name_key(text)
                code = by_name.get(key)
                if code is None and key:
                    for candidate in keys:
                        if key in candidate or candidate in key:
                            code = by_name[candidate]
                            break
                if code and code not in codes:
                    codes.append(code)
        else:
            from app.services.plan_cinema.cast_identity import names_in_scene

            codes = names_in_scene(str(attrs.get("сцена") or ""), registry)
            if not codes and not names:
                continue

        if has_names and codes == list(names):
            continue
        if not codes and not has_names:
            continue
        attrs["персонажи"] = codes
        if derive_from_text:
            attrs["персонажи_из_текста"] = True
        await apply.write_scene_attrs(session, project, str(frame.uuid), attrs)
        mapped += len(codes)
    return mapped


def _is_variation_card(item: Mapping[str, Any]) -> bool:
    """Карточка-вариация: у неё заполнено ``правила`` (id основы)."""
    rules = str(item.get("правила") or item.get("rules") or "").strip()
    if rules:
        return True
    name = str(item.get("имя") or item.get("name") or "").casefold()
    return "вариация" in name


async def _apply_scene_roles_from_reply(
    session: Any,
    project: Any,
    scene_roles: Sequence[Any],
) -> int:
    """``сцены`` из ответа «Персонажей»: номер сцены + имена → коды в attrs.

    Модель читает текст сцены целиком и сама называет, кто в ней есть, — это
    точнее текстового разбора по словам (он цепляется за падежи и роли).
    Имена ищутся в реестре по полному имени и по части до запятой. Неизвестное
    имя не выдумывает код. Транзакцию не коммитит.
    """
    apply = _apply()
    registry = await apply.load_characters(session, project)
    by_name: dict[str, str] = {}
    for code, item in registry.items():
        name = str(item.get("имя") or item.get("name") or "")
        for key in (_name_key(name), _name_key(name.split(",")[0])):
            if key:
                by_name.setdefault(key, str(code))
    frames = {int(frame.number): frame for frame in await apply.load_scenes(session, project)}
    applied = 0
    for raw in scene_roles:
        if not isinstance(raw, Mapping):
            continue
        try:
            number = int(raw.get("номер") or 0)
        except (TypeError, ValueError):
            continue
        frame = frames.get(number)
        if frame is None:
            continue
        names = raw.get("персонажи")
        if not isinstance(names, list):
            continue
        codes: list[str] = []
        for name in names:
            key = _name_key(name)
            if not key:
                continue
            code = by_name.get(key) or by_name.get(_name_key(str(name).split(",")[0]))
            if code is None:
                for candidate, candidate_code in by_name.items():
                    if key in candidate or candidate in key:
                        code = candidate_code
                        break
            if code and code not in codes:
                codes.append(code)
        attrs = dict(frame.attrs) if isinstance(frame.attrs, dict) else {}
        attrs["персонажи"] = codes
        attrs["персонажи_из_сцен"] = True
        await apply.write_scene_attrs(session, project, str(frame.uuid), attrs)
        applied += len(codes)
    return applied


def _scene_attrs(raw: Mapping[str, Any], plan_refs: list[str]) -> dict[str, Any]:
    """``attrs`` ячейки сцены из карточки модели: все поля, ничего не теряем.

    Раньше здесь был жёсткий список из 11 ключей, и ``примечание`` (а также
    любое поле, которое модель добавила сама) в базу не попадало: результат в
    БД расходился с artifact, следующие шаги этих данных не видели.
    """
    attrs: dict[str, Any] = {
        "источник": "pk",
        "id_плана": list(plan_refs),
        "место": str(raw.get("место") or ""),
        "персонажи": list(raw.get("персонажи") or []),
        "предметы": list(raw.get("предметы") or []),
        "событие": str(raw.get("событие") or ""),
        "сцена": str(raw.get("сцена") or ""),
        "примечание": str(raw.get("примечание") or ""),
        # Врезка (П3): поля необязательные, у обычной сцены просто false/0.
        "сцена_вставка": bool(raw.get("сцена_вставка") or False),
        "возврат_к_сцене": int(raw.get("возврат_к_сцене") or 0),
        "продолжение_фона": bool(raw.get("продолжение_фона") or False),
    }
    for key, value in raw.items():
        name = str(key)
        if name in attrs or name in ("номер", "id_плана", "источник"):
            continue
        attrs[name] = value
    return attrs


async def _ensure_scene_cells(
    session: Any,
    project: Any,
    scenes: list[dict[str, Any]],
    step1: list[dict[str, Any]],
) -> list[Any]:
    """Ячейки ``Frame`` сцен: создать при первом прогоне, иначе обновить ``attrs``.

    Сцена — ячейка ``Frame`` (``Scene`` только папка), ``voiceover_text=""``.
    Старые ячейки проекта не трогаются: при первом прогоне создаются новые
    сцены, при повторном обновляются только сцены ``attrs["источник"] == "pk"``.
    """
    apply = _apply()
    from app.models import Frame, FrameStatus, Scene
    from app.services.db_v2 import new_frame_uuid

    refs_by_number = {
        int(item.get("номер") or 0): list(item.get("id_плана") or [])
        for item in step1
        if isinstance(item, dict)
    }
    existing = await apply.load_scenes(session, project)
    if existing and len(existing) != len(scenes):
        # План переписали — число сцен поменялось. Старые ячейки не удаляем:
        # снимаем метку источника, чтобы группа их больше не видела, и создаём
        # новый комплект. Так повторный прогон не упирается в «12 → 11».
        logger.warning(
            "[#%s] сцен было %s, стало %s — старые ячейки сняты с учёта",
            getattr(project, "id", "?"),
            len(existing),
            len(scenes),
        )
        for frame in existing:
            attrs = dict(frame.attrs) if isinstance(frame.attrs, dict) else {}
            # Всё, что делало ячейку «живой» для следующих нод, убираем: иначе
            # архивные сцены висят в очереди «Картинок» под номерами 1000xx и
            # просят генерацию по старым промтам. «удалён» — штатная пометка,
            # по ней платная генерация пропускает кадр навсегда.
            attrs = {
                "источник": "pk_archived",
                "архив_номер": attrs.get("номер") or attrs.get("архив_номер"),
                "удалён": True,
                "пометка": "архив прежнего разбиения по плану",
            }
            frame.attrs = attrs
            frame.image_prompt = ""
            frame.animation_prompt = ""
            frame.status = FrameStatus.planned
            # Номер уникален в проекте: архивным ячейкам отдаём смещённый
            # диапазон, чтобы новый комплект сцен занял номера 1..N.
            frame.number = 100000 + int(getattr(frame, "id", 0) or 0)
            frame.sort_key = 1000000.0 + float(getattr(frame, "id", 0) or 0)
        await session.flush()
        existing = []
    if existing:
        for frame, raw in zip(existing, scenes, strict=False):
            number = int(raw.get("номер") or 0)
            attrs = _scene_attrs(raw, refs_by_number.get(number, []))
            await apply.write_scene_attrs(session, project, str(frame.uuid), attrs)
        return existing

    scene = (
        (await session.execute(__import__("sqlalchemy").select(Scene).where(Scene.project_id == project.id)))
        .scalars()
        .first()
    )
    if scene is None:
        scene = Scene(project_id=project.id, sort_key=10.0, title="main")
        session.add(scene)
        await session.flush()
    cells: list[Frame] = []
    for index, raw in enumerate(scenes, 1):
        number = int(raw.get("номер") or index)
        frame = Frame(
            project_id=project.id,
            number=index,
            voiceover_text="",
            meaning=str(raw.get("событие") or ""),
            duration_seconds=None,
            uuid=new_frame_uuid(),
            sort_key=float(index) * 10.0,
            scene_id=scene.id,
            status=FrameStatus.planned,
            attrs=_scene_attrs(raw, refs_by_number.get(number, [])),
        )
        session.add(frame)
        cells.append(frame)
    await session.flush()
    return cells


async def _run_skeleton(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Шаг 3: сцены шага 1 → текст действия и `attrs` ячеек сцен."""
    data = _require_scenes_artifact(project)
    characters = await _apply().load_characters(session, project)
    master = _read_master(project, node_key, _BY_KIND["skeleton"])
    from app.services.plan_cinema.semantic_node_batches import skeleton_scenes

    scenes = await skeleton_scenes(project, node_key, master, data, _registry_list(characters))
    step1 = [item for item in data.get("сцены") or [] if isinstance(item, dict)]
    cells = await _ensure_scene_cells(session, project, scenes, step1)
    return NodeResult(
        reply_text=(
            f"каркас: сцен {len(cells)}, у каждой attrs источник=pk, "
            'voiceover_text=""'
        )
    )


def _plan_points(project: Any) -> list[tuple[str, str]]:
    """Пункты плана с кодами: артефакт «Сцены» важнее нумерации прозы.

    Нода «Сцены» формулирует свои опорные точки (``пункты`` с кодами P1..Pn) и
    ссылается на них в ``id_плана``. Нумерация абзацев сырой прозы — другая
    нумерация: тот же код P2 там означает чужой абзац, и «Диалоги» получали
    план не про свою сцену (модель честно отвечала «нет речи»). Поэтому берём
    пункты из артефакта сцен, а на нумерацию прозы падаем только если артефакта
    нет.
    """
    artifact = _scenes_artifact(project) or {}
    points: list[tuple[str, str]] = []
    for item in artifact.get("пункты") or []:
        if not isinstance(item, Mapping):
            continue
        code = str(item.get("код") or "").strip()
        text = " ".join(str(item.get("текст") or "").split())
        if code and text:
            points.append((code, text))
    if points:
        return points
    return _split().num_plan_points(_source().read_plan_text(project))


async def _run_dialogues(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Шаг 4: по сцене → ``attrs["речь"]``; гейты R-DLG-FORM и R-DLG-SPEAKER."""
    apply = _apply()
    gates = _gates()
    scenes = await apply.load_scenes(session, project)
    if not scenes:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет сцен — сначала «Сцены по плану»"
        )
    characters = await apply.load_characters(session, project)
    registry_codes = sorted(characters)
    # Сцены могли переписать уже после «Персонажей» (повторный прогон одного
    # шага): в attrs снова имена, а модель пишет реплики кодами c0N — гейт
    # R-DLG-SPEAKER бракует верный диалог. Пересобираем коды из реестра здесь
    # же, чтобы нода работала при частичном прогоне, а не только по цепочке.
    if registry_codes:
        remapped = await _map_scene_characters_to_codes(session, project)
        if remapped:
            logger.info(
                "[#%s] %s: персонажи сцен → коды реестра, заменено %s",
                getattr(project, "id", "?"),
                node_key,
                remapped,
            )
            await session.commit()
            scenes = await apply.load_scenes(session, project)
    plan_points = _plan_points(project)
    plan_by_code = dict(plan_points)
    master = _read_master(project, node_key, _BY_KIND["dialogues"])
    # Один пункт плана — одна сцена с речью. Владелец словесного действия
    # определяется по говорящим из реестра, остальные сцены этого пункта
    # получают пометку «уже отыграно» (план → номер сцены-владельца).
    speech_owners = _speech_points_owners(
        [_scene_dict(frame) for frame in scenes], plan_by_code, characters
    )
    # Промт каждой semantic child собирает адаптер из её исходных пунктов.
    jobs: list[tuple[dict[str, Any], str]] = [(_scene_dict(frame), "") for frame in scenes]

    semantic_audits: dict[str, Any] = {}

    async def _ask_scene(job: tuple[dict[str, Any], str]) -> tuple[dict[str, Any], dict[str, Any]]:
        from app.services.plan_cinema.adaptive_semantic import scene_dialogue

        scene, _prompt = job
        scene, speech = await scene_dialogue(
            project, node_key, scene, plan_points, speech_owners, characters, master
        )
        semantic_audits[str(scene["номер"])] = {
            "accepted": True, "speech": speech,
            "participants": list(scene.get("персонажи") or []),
        }
        apply.save_artifact(project, node_key, "dialogues-semantic-audit.json", semantic_audits)
        return scene, speech

    written = 0
    # Итог по сценам — для артефакта: без файла вкладка «Результат» у диалогов
    # пустая, хотя речь записана в кадры.
    speeches: list[dict[str, Any]] = []
    speeches_by_number: dict[str, dict[str, Any]] = {}

    async def _commit(answer: tuple[dict[str, Any], dict[str, Any]]) -> bool:
        nonlocal written
        scene, payload = answer
        speech = _normalize_speech_payload(payload)
        problems = gates.dialog_problems(
            speech,
            list(scene.get("персонажи") or []),
            registry_codes,
            # План этой сцены для требования «в плане реплика — значит не „нет“».
            # Владелец 2026-11-20: требование отключено — нода не имеет права
            # падать из-за того, что модель честно ответила «нет». Дальше решает
            # человек, а не гейт.
            plan_text="",
            max_replicas=None,
        )
        if problems:
            raise RuntimeError(
                f"#{getattr(project, 'id', '?')} {node_key}: сцена {scene['номер']}, "
                f"R-DLG fail — {json.dumps(problems[:8], ensure_ascii=False)}"
            )
        await apply.write_scene_attrs(
            session, project, scene["id"],
            {"речь": speech, "персонажи": list(scene.get("персонажи") or [])},
        )
        row = {"номер": scene["номер"], "тип": speech.get("тип") or "нет"}
        reply_lines = speech.get("реплики") or []
        row["реплик"] = len(reply_lines)
        if reply_lines:
            row["речь"] = reply_lines
            speeches_by_number[str(scene["номер"])] = row
            written += 1
        # Коммитим каждую сцену: иначе длинная транзакция шага держит write-lock
        # SQLite, и учёт LLM (`llm_ledger`) не может вставить строку — каждый
        # вызов ждёт освобождения блокировки (~66 с на сцену). Плюс прогресс
        # переживает падение ноды.
        await session.commit()
        return semantic_audits.get(str(scene["номер"]), {}).get("accepted") is True

    size, stagger = _parallel_limits()
    logger.info(
        "[#%s] %s: сцен %s, пачка %s, пауза %.1f с",
        getattr(project, "id", "?"),
        node_key,
        len(jobs),
        size,
        stagger,
    )
    await _run_in_batches(
        jobs,
        _ask_scene,
        _commit,
        size=size,
        stagger=stagger,
        project_id=getattr(project, "id", "?"),
        node_key=node_key,
        label=lambda job: job[0]["номер"],
        rolling=True,
    )
    speeches = [
        speeches_by_number[str(scene["номер"])]
        for scene, _prompt in jobs
        if str(scene["номер"]) in speeches_by_number
    ]
    path = apply.save_artifact(
        project,
        node_key,
        ARTIFACT_DIALOGUES,
        {
            "сцены": speeches,
            "сцен_с_речью": written,
            "сцен_всего": len(jobs),
        },
    )
    return NodeResult(
        reply_text=f"диалоги: сцен с речью {written}, R-DLG-FORM/SPEAKER pass",
        output_paths=[path],
    )


def _shot_prompt_from_fields(
    shot: dict[str, Any], scene: dict[str, Any], background: dict[str, Any] | None
) -> str:
    """Собрать ``промт_картинки`` кадра из его же полей, если модель его не дала.

    Модель иногда оставляет промт только у K1 и у промта конца. Дырку в
    обязательном поле не оставляем: собираем тот же текст из плана, ракурса,
    высоты, фона сцены и действия кадра. Это не выдумка, а компоновка уже
    принятых полей кадра.
    """
    parts: list[str] = []
    if shot.get("план"):
        parts.append(f"План {shot['план']}.")
    if shot.get("ракурс"):
        parts.append(f"Ракурс {shot['ракурс']}.")
    if shot.get("высота"):
        parts.append(f"Высота {shot['высота']}.")
    if shot.get("объект"):
        parts.append(f"Объект {shot['объект']}.")
    place = str(scene.get("место") or "").strip()
    if place:
        parts.append(f"Место: {place}.")
    if shot.get("кто_где"):
        parts.append(f"Композиция и положение камеры: {str(shot['кто_где']).rstrip('.')}.")
    if str(shot.get("позы") or "").strip():
        parts.append(f"Изображаемое мгновение: {str(shot['позы']).rstrip('.')}.")
    elif shot.get("действие"):
        parts.append(f"Действие: {str(shot['действие']).rstrip('.')}.")
    if background:
        for key in ("описание", "свет", "время"):
            value = str(background.get(key) or "").strip()
            if value:
                parts.append(f"{value.rstrip('.')}.")
        shot_background = str(shot.get("фон") or "").strip()
        if shot_background:
            parts.append(f"В кадре видно: {shot_background.rstrip('.')}.")
    if shot.get("кто"):
        parts.append(f"В кадре: {shot['кто']}.")
    return _clamp(" ".join(parts), 4700)


def _clamp(text: str, limit: int) -> str:
    """Обрезать по границе предложения, не длиннее ``limit``."""
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for separator in (". ", "! ", "? ", "; "):
        position = cut.rfind(separator)
        if position > limit // 2:
            return cut[: position + 1]
    return cut.rstrip()


# ── Непрерывность и камера кадров: детерминированная нормализация ────────────

#: Код персонажа в полях кадра: ``c01``, ``c12``.
_PERSON_CODE_RE = re.compile(r"c\d{2}")
#: Слова стороны в поле ``где``. Порядок важен: «в центре» раньше «по центру».
_SIDE_WORDS: tuple[str, ...] = (
    "слева",
    "справа",
    "в центре",
    "по центру",
    "на переднем плане",
    "в глубине",
)
#: Глаголы перехода: только они разрешают персонажу сменить сторону между кадрами.
_MOVE_WORDS: tuple[str, ...] = (
    "переш",
    "переход",
    "подош",
    "отош",
    "отход",
    "вста",
    "сел ",
    "села",
    "шагн",
    "вош",
    "выш",
    "обош",
    "оберн",
    "поверн",
    "перебеж",
    "подбеж",
    "уход",
    "ушё",
    "двину",
    "сдвину",
    "приблиз",
)
#: Канонные значения камеры — по ним и только по ним правится текст промта.
_CAMERA_VALUES: dict[str, tuple[str, ...]] = {
    "план": ("ДАЛЬНИЙ", "ОБЩИЙ", "СРЕДНИЙ", "СРЕДНЕ-КРУПНЫЙ", "КРУПНЫЙ", "ДЕТАЛЬ"),
    "ракурс": ("фронт", "3/4", "с плеча", "сверху", "снизу", "макро"),
    "высота": ("уровень глаз", "снизу вверх", "сверху вниз"),
}
#: Фрагмент камеры в промте: «план ОБЩИЙ, ракурс фронт, высота уровень глаз».
_CAMERA_FRAGMENT_RE = re.compile(
    r"(?i)(?<![\w-])(план|ракурс|высота)\s+([^,.;\n]+)"
)


def _card_codes(shot: Mapping[str, Any]) -> set[str]:
    """Коды персонажей из поля ``кто``."""
    return set(_PERSON_CODE_RE.findall(str(shot.get("кто") or "")))


def _card_people(shot: Mapping[str, Any]) -> dict[str, str]:
    """Код → имя персонажа из поля ``кто``: «Аделфус (c01), Геннэдиус (c05)»."""
    text = str(shot.get("кто") or "")
    people: dict[str, str] = {}
    for match in _PERSON_CODE_RE.finditer(text):
        head = re.split(r"[,;]", text[: match.start()])[-1].strip(" .,:;()")
        for word in head.split():
            if word[:1].isupper():
                people.setdefault(match.group(0), word)
                break
    return people


def _sides_by_code(shot: Mapping[str, Any]) -> dict[str, str]:
    """Сторона каждого персонажа в ``где``: код → «слева»/«справа»/…"""
    text = str(shot.get("где") or "")
    if not text:
        return {}
    names = _card_people(shot)
    sides: dict[str, str] = {}
    for clause in re.split(r"[;.]", text):
        for piece in re.split(r",", clause):
            piece_fold = piece.casefold()
            side = next((word for word in _SIDE_WORDS if word in piece_fold), "")
            if not side:
                continue
            codes = _PERSON_CODE_RE.findall(piece)
            if codes:
                for code in codes:
                    sides.setdefault(code, side)
                continue
            for code, name in names.items():
                if name and re.search(
                    rf"(?i)(?<![\w-]){re.escape(name)}(?![\w-])", piece
                ):
                    sides.setdefault(code, side)
    return sides


def _motion_text(shot: Mapping[str, Any]) -> str:
    """Текст кадра для поиска глаголов перехода."""
    parts = (shot.get("где"), shot.get("позы"), shot.get("действие"))
    return " ".join(str(part or "") for part in parts).casefold()


def _rewrite_camera_text(shot: dict[str, Any]) -> None:
    """Переписать фрагмент камеры в промтах кадра под поля ``план/ракурс/высота``.

    Промт «Шотов» пишет камеру строчными через запятую: «Линза 35 мм, план ОБЩИЙ,
    ракурс фронт, высота уровень глаз». Меняются только канонные значения, чтобы
    не портить фразы вида «крупный план героя»; если фрагмента нет — камера
    дописывается предложением.
    """
    plan = str(shot.get("план") or "").strip()
    angle = str(shot.get("ракурс") or "").strip()
    height = str(shot.get("высота") or "").strip()
    wanted = {"план": plan, "ракурс": angle, "высота": height}
    if not any(wanted.values()):
        return
    canonical = {
        key: {value.casefold() for value in values}
        for key, values in _CAMERA_VALUES.items()
    }

    for field_name in ("промт_картинки",):
        text = str(shot.get(field_name) or "").strip()
        if not text:
            continue
        rewritten = {"план": False, "ракурс": False, "высота": False}

        def _replace(match: re.Match[str]) -> str:
            key = match.group(1).casefold()
            value = str(match.group(2) or "").strip().casefold()
            if not wanted[key] or value not in canonical[key]:
                return match.group(0)
            rewritten[key] = True
            return f"{match.group(1)} {wanted[key]}"

        text = _CAMERA_FRAGMENT_RE.sub(_replace, text)
        if sum(rewritten.values()) < 2:
            text = (
                f"{text.rstrip('.')}. "
                f"План {plan or 'ОБЩИЙ'}, ракурс {angle or 'фронт'}, "
                f"высота {height or 'уровень глаз'}."
            )
        shot[field_name] = _clamp(text, 4700)


def _normalize_reply_cameras(kadry: list[dict[str, Any]], speech: Mapping[str, Any]) -> None:
    """Закрепить камеру кадра с репликой (П8): диалог — «с плеча», монолог — КРУПНЫЙ.

    Модель ставит репликам «глухой фронт» и случайные планы; снимаем с неё это
    решение: крупность и угол кадра реплики задаёт правило, а не импровизация.
    Встречная пара (две реплики подряд) по канону идёт одним планом, поэтому
    повтор сетапа здесь разрешён.
    """
    replies = [item for item in speech.get("реплики") or [] if isinstance(item, dict)]
    speakers = {str(item.get("кто") or "") for item in replies if str(item.get("кто") or "")}
    monologue = str(speech.get("тип") or "") == "монолог" or len(speakers) == 1
    for shot in kadry:
        if not str(shot.get("реплика") or "").strip():
            continue
        shot["высота"] = "уровень глаз"
        if monologue:
            shot["план"] = "КРУПНЫЙ"
            shot["ракурс"] = "фронт"
            shot["объект"] = "лицо"
        else:
            shot["план"] = "СРЕДНЕ-КРУПНЫЙ"
            shot["ракурс"] = "с плеча"
            shot["объект"] = "двое" if len(_card_codes(shot)) > 1 else "лицо"
        _rewrite_camera_text(shot)


#: Служебные слова, которые не являются якорем зоны («в центре», «на тех же местах»).
_ZONE_STOP_WORDS = frozenset(
    {
        "кадре", "кадр", "прошлом", "тех", "местах", "центре", "переднем",
        "плане", "глубине", "слева", "справа", "рядом", "стоит", "стоят",
        "сидит", "сидят", "находится", "находятся", "который", "которая",
        "после", "того", "этом", "этой", "этого", "тоже", "около", "вдоль",
        "лицом", "боком", "прямо", "чуть", "ближе", "дальше", "между",
    }
)


def _zone_tokens(shot: Mapping[str, Any]) -> set[str]:
    """Якоря зоны из ``где``: «койка», «стол», «прилавок», «проём».

    Сравниваем по основам (первые 5 букв): «Тесенна» в соседних кадрах и
    «Тесенны» — это одна и та же зона, а не смена локации. Иначе валидатор
    валил кадры, где модель назвала тот же объект в другой падежной форме.
    """
    text = str(shot.get("где") or "").casefold()
    text = text.split("на тех же местах")[0]
    return {
        word[:5]
        for word in re.findall(r"[а-яё]{4,}", text)
        if word not in _ZONE_STOP_WORDS
    }


def _zone_changed(previous: Mapping[str, Any], current: Mapping[str, Any]) -> bool:
    """Сменилась ли зона фона: у соседних кадров нет общих якорей места."""
    before = _zone_tokens(previous)
    after = _zone_tokens(current)
    if not before or not after:
        return False
    if str(previous.get("место") or "") != str(current.get("место") or ""):
        return True
    return not (before & after)


#: Минимум знаков в ``действие``: одна фраза короче — это не «начало → ход → итог».
_ACTION_MIN_CHARS = 120


def _shot_contract_problems(kadry: Sequence[Any]) -> list[str]:
    """Замечания, из-за которых ответ по сцене уходит модели на правку.

    Два требования владельца (2026-11-19):
    1) ``действие`` описывает кусок целиком — начало, ход, итог: 2–3 предложения,
       не меньше 120 знаков, без вывода-морали после тире;
    2) кадры внутри сцены не перескакивают между зонами фона без кадра перехода
       с глаголом перемещения.
    """
    shots = [item for item in kadry if isinstance(item, dict)]
    problems: list[str] = []
    for position, shot in enumerate(shots, 1):
        label = str(shot.get("id") or f"K{position}")
        action = str(shot.get("действие") or "").strip()
        if not action:
            problems.append(f"{label}: пустое действие кадра")
    for position, (previous, current) in enumerate(
        zip(shots, shots[1:], strict=False), 2
    ):
        label = str(current.get("id") or f"K{position}")
        if not _zone_changed(previous, current):
            continue
        if any(word in _motion_text(current) for word in _MOVE_WORDS):
            continue
        problems.append(
            f"{label}: кадр сразу в другой зоне, чем прошлый "
            f"({str(previous.get('где') or '')[:60]!r} → {str(current.get('где') or '')[:60]!r}) — "
            "нужен кадр перехода с глаголом перемещения (встаёт, шагает, подходит) "
            "или та же зона, что в прошлом кадре"
        )
    problems.extend(_people_named_problems(shots))
    return problems


#: Код персонажа без имени: «Персонаж c01», «персонаж c09», «человек c03».
_ANON_PERSON_RE = re.compile(r"(?i)персонаж\w*\s+\(?c\d{2}\)?")
#: Одна пара «имя (код)» в поле «кто».
_NAMED_PERSON_RE = re.compile(r"\S.*?\(c\d{2}\)")
#: Разделитель людей в «кто»: запятая, плюс, косая черта или союз «и».
_PEOPLE_SPLIT_RE = re.compile(r"\s*(?:[,;+/]|\sи\s)\s*")


def _people_named_problems(shots: Sequence[dict[str, Any]]) -> list[str]:
    """Кадры не называют людей кодом вместо имени.

    Реестр персонажей теперь уходит в промт отдельным блоком ``{{РЕЕСТР}}``:
    без этой проверки модель при нехватке имени писала «Персонаж c01», и
    генератор картинок не знал, кого рисовать (владелец, 2026-11-20).
    """
    problems: list[str] = []
    for position, shot in enumerate(shots, 1):
        label = str(shot.get("id") or f"K{position}")
        who = str(shot.get("кто") or "").strip()
        fields = {
            "кто": who,
            "действие": str(shot.get("действие") or ""),
            "промт_картинки": str(shot.get("промт_картинки") or ""),
        }
        for name, value in fields.items():
            match = _ANON_PERSON_RE.search(value)
            if match:
                problems.append(
                    f"{label}: в `{name}` персонаж назван без имени — {match.group(0)!r}. "
                    "Возьми имя, внешность и одежду из реестра персонажей и пиши "
                    "«Имя (c0N)»; код без имени — брак"
                )
                break
        if not who:
            continue
        # В кадре бывает несколько людей: промт разрешает список «Иван (c01),
        # Пётр (c02)», и генератору картинок он нужен целиком. Проверяем каждую
        # пару, а не строку целиком (иначе валидный список считался браком).
        people = [part for part in _PEOPLE_SPLIT_RE.split(who) if part.strip()]
        bad = [part for part in people if not _NAMED_PERSON_RE.fullmatch(part.strip())]
        if bad:
            problems.append(
                f"{label}: в `кто` нет пары «имя (код)» — {bad[0][:60]!r}. Пиши людей "
                "именами из реестра с кодом: «Иван (c01), Пётр (c02)». Группы без "
                "кода реестра (семья, преследователи, мечники) в `кто` не пиши"
            )
    return problems



def _normalize_kadry(
    kadry: list[Any],
    speech: dict[str, Any],
    scene: dict[str, Any],
    background: dict[str, Any] | None = None,
) -> list[Any]:
    """Нормализовать поля раскадровки без создания промтов изображений."""
    out: list[Any] = []
    for shot in kadry:
        if not isinstance(shot, dict):
            out.append(shot)
            continue
        row = dict(shot)
        for field_name in ("промт_картинки", "план", "ракурс", "высота", "линза", "камера", "camera"):
            row.pop(field_name, None)
        space = row.get("пространство")
        if isinstance(space, dict):
            row["пространство"] = {key: value for key, value in space.items() if key != "camera"}
        from app.services.plan_cinema.shot_dialogue import insert_source_dialogue

        row = insert_source_dialogue(row, speech)
        # Пара старт/конец — забота отдельной ноды: чужие поля не тащим.
        for legacy in ("старт", "конец", "точность", "причина", "промт_старт", "промт_конец"):
            row.pop(legacy, None)
        row.pop("номер", None)
        # Сквозные данные сцены: номер сцены и место одни на все кадры.
        row.setdefault("сцена", int(scene.get("номер") or 0))
        row.setdefault("место", str(scene.get("место") or ""))
        # Код фона — из сцены, а не из ответа модели: у одиночного места кода
        # нет (пустая строка), у повторяющегося его проставит нода «Фоны».
        row["фон_код"] = str(scene.get("фон") or "").strip()
        out.append(row)
    return out


class _ShotAttempt(NamedTuple):
    """Один ответ модели по сцене: нормализованная лестница и её замечания."""

    kadry: list[Any]
    problems: list[str]


def _shots_size_registry(
    registry: Sequence[Mapping[str, Any]] | None,
    scene: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Компактный реестр размера только для персонажей текущей сцены."""
    codes = {
        str(code.get("id") if isinstance(code, Mapping) else code)
        for code in (scene.get("персонажи") or [])
    }
    rows: list[dict[str, Any]] = []
    for row in registry or []:
        if not isinstance(row, Mapping) or str(row.get("id") or "") not in codes:
            continue
        rows.append({
            "id": row.get("id"),
            "имя": row.get("имя"),
            "размер": row.get("размер"),
        })
    return rows


async def _plan_scene_shots(
    project: Any,
    node_key: str,
    scene: dict[str, Any],
    speech: dict[str, Any],
    background: dict[str, Any] | None,
    *,
    scene_vo: str | None = None,
    previous: _ShotAttempt | None = None,
    registry: Sequence[Mapping[str, Any]] | None = None,
    logic: Mapping[str, Any] | None = None,
    _batch_mode: bool = False,
    units_mode: bool = False,
    space: Sequence[Mapping[str, Any]] | None = None,
) -> _ShotAttempt:
    """Спросить у модели кадры одной сцены и сразу прогнать код-валидатор.

    ``scene_vo`` — кусок закадрового текста этой сцены (режим VO): с ним
    берётся промт ``scenes_to_frames_plan_vo`` и модель обязана разложить весь
    кусок по кадрам. Без ``scene_vo`` — прежний промт без закадра.

    ``previous`` — прошлая попытка: её замечания уходят модели отдельным
    блоком «Исправь». Так исправляются и техсбой, и неверная раскладка закадра.

    ``registry`` — реестр персонажей ``c01…``: без него модель знает из сцены
    только коды и пишет в кадры «Персонаж c01» без имени, возраста и одежды.
    """
    if scene_vo is None:
        master = _read_master(project, node_key, _shots_spec(units_mode))
        scene_for_prompt = {key: value for key, value in scene.items() if key != "фон"}
        context = {
            "UUID_СЦЕНЫ": scene["id"],
            "СЦЕНА": _json(scene_for_prompt),
            "ЛОГИКА": _json(dict(logic or {})),
            "РЕЕСТР": _json(_shots_size_registry(registry, scene)),
        }
        if units_mode:
            context["ПРОСТРАНСТВО"] = _json(list(space or []))
        prompt = _render(master, **context)
        if "{{ЛОГИКА}}" not in master:
            prompt += "\n\nЛогика сцены (занятия до, входы, цепочка с причинами):\n" + _json(dict(logic or {}))
        if units_mode and "{{ПРОСТРАНСТВО}}" not in master:
            prompt += (
                "\n\nПространство сцены (источник позиций, карточки по логика_порядку):\n"
                + _json(list(space or []))
            )
    else:
        master = _read_vo_prompt(project, VO_SHOTS_PROMPT, node_key)
        prompt = _render_vo(
            master,
            UUID_СЦЕНЫ=scene["id"],
            СЦЕНА=_json(scene),
            РЕЧЬ=_json(speech),
            ФОН=_json(background),
            ЗАКАДР_СЦЕНЫ=scene_vo,
            РЕЕСТР=_json(list(registry or [])),
        )
    if previous is not None and previous.problems:
        prompt += (
            "\n\n## Исправь\n\nПрошлый ответ не прошёл код-валидатор. "
            "Пересобери кадры сцены целиком и устрани ровно это:\n"
            + "\n".join(f"- {item}" for item in previous.problems[:10])
            + "\nПредыдущие кадры для исправления:\n" + _json(previous.kadry)
        )
    adaptive_marker = (
        Path(project.data_dir) / "shots-adaptive" / f"scene-{scene['номер']}-oversize"
        if scene_vo is None else None
    )
    recover = adaptive_marker is not None and not _batch_mode and adaptive_marker.is_file()
    if not recover:
        try:
            payload = await _ask_json(project, node_key, prompt, "")
            ops = payload.get("ops")
            if not isinstance(ops, list) or not ops:
                raise RuntimeError(
                    f"#{getattr(project, 'id', '?')} {node_key}: сцена {scene['номер']} — "
                    "ответ без ops"
                )
            kadry: list[Any] = []
            for op in ops:
                if not isinstance(op, dict):
                    continue
                fields = op.get("fields")
                if not isinstance(fields, dict):
                    continue
                raw_kadry = fields.get("кадры")
                if isinstance(raw_kadry, list):
                    kadry.extend(_normalize_kadry(raw_kadry, speech, scene, background))
            if units_mode:
                # Единый фон шота берётся из покрываемых им звеньев Логики;
                # фон_код из ответа модели не доверяем.
                shot_inputs.assign_shot_backgrounds(kadry, logic or {})
            problems: list[str] = []
            if scene_vo is None:
                from app.services.plan_cinema.adaptive_shots import validate_scene_shots

                dialogue_ids = None
                if _batch_mode:
                    dialogue_ids = [beat["реплика"] for beat in shot_inputs.logic_beats(logic)
                                    if type(beat.get("реплика")) is int]
                problems = validate_scene_shots(kadry, scene, speech, registry=registry,
                                                logic=logic, dialogue_ids=dialogue_ids)
                if problems:
                    raise RuntimeError("Шоты не приняты: " + "; ".join(problems[:6]))
            return _ShotAttempt(kadry=kadry, problems=problems)
        except Exception as exc:
            from app.services.adaptive_batching import is_control_exception

            if scene_vo is not None or _batch_mode or is_control_exception(exc):
                raise
            assert adaptive_marker is not None
            adaptive_marker.parent.mkdir(parents=True, exist_ok=True)
            adaptive_marker.touch()
    # Recovery is outside the attempt's handler: a failed leaf must propagate
    # once, retaining successful children, rather than restarting its parent.
    from app.services.plan_cinema.adaptive_shots import recover_scene_shots

    extra: dict[str, Any] = {"space": space} if units_mode else {}
    return await recover_scene_shots(
        project, node_key, scene, speech, background, registry=registry, logic=logic,
        **extra,
    )


# ── Режим VO: закадровый текст, подведённый к «Шотам» ───────────────────────


def _vo():
    """Модуль VO-механики: деление закадра, проверки раскладки, длительности."""
    from app.services.plan_cinema import vo_shots

    return vo_shots


#: Промты режима VO — файлы в папке группы ``plan_cinema``.
VO_PARTITION_PROMPT = "plan_vo_partition"
VO_SHOTS_PROMPT = "scenes_to_frames_plan_vo"
#: Попыток деления закадра по сценам: ответ модели проверяет код (один повтор).
VO_PARTITION_ATTEMPTS = 2
#: Попыток разложить кусок сцены по кадрам, прежде чем разложить его кодом.
VO_SHOT_ATTEMPTS = 2
#: Приписка к промту QC в режиме VO: закадр — не лишнее поле и не нарушение.
VO_QC_NOTE = (
    "\n\n## Закадровый текст (режим VO)\n\n"
    "В этой сцене есть закадровый текст: поле `закадр` у каждого кадра — дословный "
    "кусок полной озвучки, склейка кусков сцены = кусок сцены. Это не заглушка и не "
    "лишнее поле: не предлагай убрать `закадр` и не считай его нарушением. Проверяй, "
    "что картинка кадра соответствует смыслу его куска.\n"
)


#: Подписи-отсылки для ПОВТОРНЫХ вхождений плейсхолдеров в промтах режима VO:
#: большие данные подставляются один раз, дальше — короткая ссылка «см. выше».
#: Без этого один закадр на 14 000 знаков размножается на десятки тысяч
#: символов (плейсхолдер упомянут в правилах и чек-листах), и шлюз отбивает
#: запрос как «промт содержит недопустимое содержимое» (код 400).
VO_PLACEHOLDER_ALIASES: dict[str, str] = {
    "СЦЕНЫ": "‹список сцен выше›",
    "ЗАКАДР": "‹полный закадр выше›",
    "ЗАКАДР_СЦЕНЫ": "‹кусок закадра сцены выше›",
    "СЦЕНА": "‹сцена выше›",
    "РЕЧЬ": "‹речь сцены выше›",
    "ФОН": "‹фон сцены выше›",
    "UUID_СЦЕНЫ": "‹UUID сцены выше›",
    "РЕЕСТР": "‹реестр персонажей выше›",
}


def _render_vo(master: str, **values: str) -> str:
    """Подстановка данных в промт режима VO: значение — один раз, дальше отсылка.

    Обычный ``_render`` заменяет все вхождения; для маленьких полей это
    нормально, но закадр и список сцен в промте VO повторяются в правилах и
    чек-листах, и все-вхождения-подстановка раздувает запрос в десятки раз.
    """
    text = str(master or "")
    for name, value in values.items():
        token = "{{" + name + "}}"
        if token not in text:
            continue
        text = text.replace(token, str(value), 1)
        text = text.replace(token, VO_PLACEHOLDER_ALIASES.get(name, f"‹{name} выше›"))
    return text


def _read_vo_prompt(project: Any, name: str, node_key: str) -> str:
    """Промт режима VO из папки группы; отсутствие файла — внятная ошибка."""
    from app.services.plan_cinema.prompt_resolution import resolve_group_prompt

    slot_id = "vo_partition" if name == VO_PARTITION_PROMPT else "vo_shots"
    try:
        text = resolve_group_prompt(project, node_key, name, slot_id=slot_id)
    except FileNotFoundError as exc:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: к «Шотам» подведён закадровый "
            f"текст, но в папке группы {GROUP_ID} нет промта {name!r}"
        ) from exc
    text = str(text or "").strip()
    if not text:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: пустой промт {name!r} режима VO"
        )
    return text


def _vo_scene_rows(scene_dicts: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Вход деления закадра: номер, место, событие и короткое описание сцены.

    Описание нужно модели, чтобы понять, о чём сцена, и привязать к ней кусок
    текста. Режем его: длинные описания вместе с полным закадром раздувают
    запрос до размера, на котором шлюз отбивает промт («недопустимое
    содержимое»); проверено на проекте 2 (пустой вход давал кривые границы —
    кусок на 7 знаков посреди ролика).
    """
    rows: list[dict[str, Any]] = []
    for scene in scene_dicts:
        event = " ".join(str(scene.get("событие") or "").split())
        action = " ".join(str(scene.get("сцена") or "").split())
        characters = [
            str(code)[:12]
            for code in (scene.get("персонажи") or [])[:3]
            if str(code).strip()
        ]
        rows.append(
            {
                "номер": int(scene["номер"]),
                "место": str(scene.get("место") or "").strip(),
                "событие": event[:200],
                "сцена": action[:300],
                "персонажи": characters,
            }
        )
    return rows


def _vo_partition_block() -> str:
    """Заголовок «Исправь» для второй попытки деления закадра."""
    return (
        "\n\n## Исправь\n\nПрошлое деление не прошло код-проверку закадра. "
        "Пересобери ответ целиком и устрани ровно это:\n"
    )


async def _vo_partition(
    project: Any,
    node_key: str,
    scene_dicts: Sequence[dict[str, Any]],
    vo_text: str,
) -> list[dict[str, Any]]:
    """Разложить исходные предложения по сценам с adaptive checkpoints."""
    from app.services.plan_cinema.adaptive_vo import partition

    master = _read_vo_prompt(project, VO_PARTITION_PROMPT, node_key)
    return await partition(project, node_key, list(scene_dicts), vo_text, master)


def _kadry_in_order(kadry: Sequence[Any]) -> list[Any]:
    """Кадры сцены по полю ``порядок`` (если оно есть), иначе как пришли.

    Раскладка закадра и длительности идут по порядку списка, поэтому список
    выравнивается по «порядок» ещё до раскладки: иначе кадр с порядком 3 мог
    бы получить текст второго.
    """
    rows = list(kadry or [])
    keyed: list[tuple[int, int, Any]] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            keyed.append((len(rows), index, row))
            continue
        raw = row.get("порядок")
        if raw is None:
            raw = row.get("номер")
        try:
            order = int(str(raw).strip())
        except (TypeError, ValueError):
            order = len(rows)
        keyed.append((order, index, row))
    keyed.sort(key=lambda item: (item[0], item[1]))
    return [row for _, _, row in keyed]


async def _run_shots_vo(
    session: Any,
    project: Any,
    *,
    node_key: str,
    source: Any,
) -> NodeResult:
    """Шаг 5 в режиме VO: закадр разложен по кадрам, темп 13.5 знака в секунду.

    Порядок: полный закадр → куски по сценам (модель + код-гейт) → кадры
    каждой сцены (семантическое деление предложений + код-гейт) → запись ``кадры``, ``voiceover_text`` сцены и
    ``duration_seconds`` → сквозная проверка «весь текст покрыт, темп 13.5».
    """
    apply = _apply()
    vo = _vo()
    from app.services.plan_cinema.adaptive_vo import scene_shots

    text = str(getattr(source, "text", "") or "").strip()
    if not vo.normalize_words(text):
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: к «Шотам» подведён закадровый "
            f"текст ({getattr(source, 'node_key', '?')}), но текст пуст — сначала нода "
            "«Закадровый текст»"
        )
    scenes = await apply.load_scenes(session, project)
    if not scenes:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет сцен — сначала «Сцены по плану»"
        )
    backgrounds = await apply.load_backgrounds(session, project)
    # Реестр персонажей обязателен: в сцене лежат только коды ``c01…``, и без
    # реестра модель писала в кадры «Персонаж c01» — имени, возраста и одежды
    # взять ей было неоткуда, генератор картинок никого не узнавал.
    characters = await apply.load_characters(session, project)
    registry = _registry_list(characters)
    scene_dicts = [_scene_dict(frame) for frame in scenes]
    # «Фоны» стоят ПОСЛЕ «Шотов»: фон собирается из кадров, поэтому на первом
    # прогоне карточки ещё нет. Это не ошибка — кадры строятся от места сцены.
    chunks = await _vo_partition(project, node_key, scene_dicts, text)
    chunk_by_number = {int(row["номер"]): row["закадр"] for row in chunks}
    # Склейка проверяется ДО вызовов модели на кадры: деление уже прошло
    # код-гейт, это страховка, и падать на ней после 32 платных сцен незачем.
    glued = " ".join(str(row.get("закадр") or "").strip() for row in chunks)
    if not vo.same_words(text, glued):
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: режим VO — куски сцен не "
            "склеиваются в полный закадровый текст (потеря или дубль слов)"
        )

    all_ops: list[dict[str, Any]] = []
    no_kadry: list[str] = []
    frames_by_number = {
        int(_scene_dict(frame)["номер"]): frame for frame in scenes
    }
    jobs: list[dict[str, Any]] = []
    for scene in scene_dicts:
        frame = frames_by_number[int(scene["номер"])]
        jobs.append(
            {
                "scene": scene,
                "frame": frame,
                "speech": _speech_of(frame),
                "background": backgrounds.get(scene["фон"])
                or _background_placeholder(scene),
                "scene_vo": chunk_by_number.get(int(scene["номер"]), ""),
            }
        )

    async def _ask_scene(job: dict[str, Any]) -> dict[str, Any]:
        """Не повторять отклонённого родителя; сохранять принятые части."""
        kadry = await scene_shots(project, node_key, job, registry)
        return {**job, "kadry": kadry}

    async def _commit(answer: dict[str, Any]) -> bool | None:
        scene = answer["scene"]
        kadry = [row for row in (answer.get("kadry") or []) if isinstance(row, dict)]
        if not kadry:
            no_kadry.append(
                f"сцена {scene['номер']}: {answer.get('skip_reason') or 'нет кадров'}"
            )
            return False
        kadry = vo.with_durations(kadry)
        kadry = [{**row, "номер": index} for index, row in enumerate(kadry, 1)]
        scene_vo = str(answer.get("scene_vo") or "")
        seconds = round(
            sum(float(row.get("длительность") or 0) for row in kadry), 2
        )
        await apply.write_scene_attrs(
            session, project, scene["id"], {"кадры": kadry}
        )
        frame = answer["frame"]
        frame.voiceover_text = scene_vo
        frame.duration_seconds = seconds
        await session.flush()
        all_ops.append({"frame_uuid": scene["id"], "fields": {"кадры": kadry}})
        # Коммит на сцену: готовые сцены не теряются, write-lock SQLite не
        # держится через все вызовы модели (тот же BUG-006, что в dialogues).
        await session.commit()

    size, stagger = _parallel_limits()
    logger.info(
        "[#%s] %s: режим VO, сцен %s, закадр %s зн, пачка %s, пауза %.1f с",
        getattr(project, "id", "?"),
        node_key,
        len(jobs),
        len(text),
        size,
        stagger,
    )
    if jobs:
        await _run_in_batches(
            jobs,
            _ask_scene,
            _commit,
            size=size,
            stagger=stagger,
            project_id=getattr(project, "id", "?"),
            node_key=node_key,
            label=lambda job: job["scene"]["номер"],
            rolling=True,
        )
    if no_kadry:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: режим VO — без кадров остались "
            f"сцены: {json.dumps(no_kadry[:8], ensure_ascii=False)}. Закадр обязан быть "
            "разложен по всем сценам"
        )
    order = {scene["id"]: int(scene["номер"]) for scene in scene_dicts}
    all_ops.sort(key=lambda op: order[op["frame_uuid"]])
    final_vo = " ".join(str(row.get("закадр") or "") for op in all_ops for row in op["fields"]["кадры"])
    if not vo.same_words(text, final_vo):
        raise RuntimeError("VO final shots: исходные слова потеряны, повторены или переставлены")
    summary = vo.vo_rate_summary(text, chunks)
    written = round(
        sum(
            float(row.get("длительность") or 0)
            for op in all_ops
            for row in op["fields"]["кадры"]
        ),
        2,
    )
    # Сверяем не с длиной всего закадра, а с текстом, который физически лёг в
    # кадры: пробелы на стыках сцен (31 штука на 32 сцены) — паузы, их нет ни
    # в одном кадре, иначе гейт рушился бы на любом длинном проекте.
    shot_chars = sum(
        len(str(row.get("закадр") or "").strip()) for row in chunks
    )
    expected = round(shot_chars / vo.VO_CHARS_PER_SEC, 2)
    delta = round(written - expected, 2)
    tolerance = max(0.5, 0.02 * max(1, len(chunks)))
    if abs(delta) > tolerance:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: режим VO — длительность "
            f"{written} с не сходится с темпом 13.5 знака/сек ({expected} с, "
            f"расхождение {delta:+.2f} с при допуске {tolerance:.2f}). "
            "Раскладка потеряла или добавила текст"
        )
    pauses = round((len(chunks) - 1) / vo.VO_CHARS_PER_SEC, 2) if len(chunks) > 1 else 0.0
    path = apply.save_artifact(
        project,
        node_key,
        ARTIFACT_SHOTS,
        {
            "ops": all_ops,
            "закадр_план": chunks,
            "закадр_источник": str(getattr(source, "node_key", "") or ""),
            "темп_зн_в_сек": vo.VO_CHARS_PER_SEC,
            "секунд": written,
            "секунд_в_кадрах": expected,
            "паузы_между_сценами_сек": pauses,
        },
    )
    kadrov = sum(len(op["fields"]["кадры"]) for op in all_ops)
    reply = (
        f"шоты (VO): сцен {len(all_ops)}, кадров {kadrov}, закадр {summary['chars']} зн = "
        f"{written} с при {vo.VO_CHARS_PER_SEC} зн/с, покрытие VO pass"
    )
    if pauses:
        reply += f" (+{pauses:.2f} с пауз на стыках сцен не входят в кадры)"
    logger.info("[#%s] %s: %s", getattr(project, "id", "?"), node_key, reply)
    return NodeResult(reply_text=reply, output_paths=[path])


async def _run_locations(session: Any, project: Any, *, node_key: str) -> NodeResult:
    from app.services.plan_cinema.semantic_node_batches import location_plan

    apply = _apply()
    scenes = await apply.load_scenes(session, project)
    if not scenes:
        raise RuntimeError("Нет сцен для ноды «Локации»")
    await _map_scene_characters_to_codes(session, project)
    registry = _registry_list(await apply.load_characters(session, project))
    master = _read_master(project, node_key, _BY_KIND["locations"])

    async def ask(text: str) -> Any:
        return await _ask_json(project, node_key, text, "Планирование локаций.")

    path = Path(project.data_dir) / "spatial-layout-v1.json"
    plan = await location_plan(
        path, [_scene_dict(frame) for frame in scenes], registry, ask,
        master=master, project=project, node_key=node_key,
    )
    artifact = apply.save_artifact(project, node_key, "locations.json", plan)
    return NodeResult(reply_text=f"Локации: {len(plan['locations'])}, сцен: {len(plan['scenes'])}", output_paths=[artifact, path])


async def _run_light(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """One lighting/effects profile per location, cached by per-location source.

    The call is per location: one refusal or malformed answer cannot poison the
    other locations, and an unchanged location is not paid for twice.  The
    result is a project-level JSON file; the image nodes read exactly that file
    and record each profile's ``profile_sha`` in their manifests.
    """
    import asyncio

    from app.services.node_progress import accept_root, begin_roots
    from app.services.plan_cinema import location_lights as light_store

    apply = _apply()
    plan = light_store.spatial_plan(project)
    scenes_by_number: dict[int, Any] = {}
    for frame in await apply.load_scenes(session, project):
        try:
            scenes_by_number[int(getattr(frame, "number", 0) or 0)] = frame
        except (TypeError, ValueError):
            continue

    master = _read_master(project, node_key, _BY_KIND["light"])
    previous = light_store.load_profiles(project)
    previous_locations = previous.get("locations") or {}
    locations = plan["locations"]

    grouped: dict[str, list[dict[str, Any]]] = {str(key): [] for key in locations}
    for number, binding in plan["scenes"].items():
        if not isinstance(binding, dict):
            continue
        location_id = str(binding.get("location_id") or "")
        if location_id not in grouped:
            continue
        try:
            scene_number = int(number)
        except (TypeError, ValueError):
            scene_number = 0
        frame = scenes_by_number.get(scene_number)
        context = {"номер": scene_number}
        context.update(light_store.scene_context(getattr(frame, "attrs", None)))
        grouped[location_id].append(context)

    kept: dict[str, dict[str, Any]] = {}
    pending: list[tuple[str, str, Any, list[dict[str, Any]]]] = []
    reused = 0
    for location_id in sorted(grouped):
        passport = locations.get(location_id)
        if not isinstance(passport, dict):
            continue
        scenes = sorted(grouped[location_id], key=lambda row: int(row.get("номер") or 0))
        source = light_store.source_key(
            location_id=location_id,
            passport=passport,
            scenes=scenes,
            master=master,
        )
        old = previous_locations.get(location_id)
        if (
            isinstance(old, dict)
            and old.get("source_key") == source
            and light_store.has_profile(old)
        ):
            kept[location_id] = dict(old)
            reused += 1
            continue
        pending.append((location_id, source, passport, scenes))

    begin_roots(len(kept) + len(pending))
    for location_id in kept:
        accept_root(location_id)

    def _persist_profiles() -> None:
        light_store.save_profiles(
            project,
            {"version": 1, "updated_at": light_store._now(), "locations": kept},
        )

    if not pending:
        path = light_store.profiles_path(project)
        if not path.is_file():
            _persist_profiles()
        reply = f"Свет и эффекты: {len(kept)} локаций, пересчитано 0, из кэша {reused}"
        return NodeResult(reply_text=reply, output_paths=[path])

    parallel, _stagger = _parallel_limits(project)
    semaphore = asyncio.Semaphore(max(1, parallel))

    async def one(location_id: str, source: str, passport: Any, scenes: list[dict[str, Any]]):
        prompt = _render(master, ЛОКАЦИЯ=_json(passport), СЦЕНЫ=_json(scenes))
        last_payload: Any = None
        last_error: Exception | None = None
        async with semaphore:
            for attempt in range(2):
                ask = prompt
                if attempt and last_error is not None:
                    ask += (
                        "\n\nПредыдущий ответ не принят. Исправь и верни заново только JSON "
                        "с полями lighting и effects:\n"
                        + str(last_error)
                    )
                    if last_payload is not None:
                        ask += "\nПредыдущий ответ:\n" + _json(last_payload)
                try:
                    payload = await _ask_json(project, node_key, ask, "Свет и эффекты локации.")
                    last_payload = payload
                    values = light_store.normalize_profile_output(payload)
                    break
                except Exception as exc:  # noqa: BLE001 — per-location retry, остальные не валим
                    last_error = exc
            else:
                return location_id, source, None, last_error
        # Persist inside the worker so a completed answer survives even if the
        # coordinator is cancelled before it drains as_completed().
        kept[location_id] = light_store.make_profile(
            location_id,
            values,
            source_key=source,
            previous=previous_locations.get(location_id),
        )
        _persist_profiles()
        accept_root(location_id)
        return location_id, source, values, None

    failures: dict[str, str] = {}
    created = 0
    pending_calls = [
        asyncio.create_task(one(location_id, source, passport, scenes))
        for location_id, source, passport, scenes in pending
    ]
    try:
        for finished in asyncio.as_completed(pending_calls):
            location_id, source, values, error = await finished
            if error is not None or not isinstance(values, dict):
                failures[location_id] = str(error or "пустой профиль")
                continue
            created += 1
    finally:
        # as_completed() on Python 3.12 does not cancel its child tasks. Stop
        # in-flight paid calls promptly when the user hits Stop, and wait for
        # them to settle before leaving the node.
        for task in pending_calls:
            if not task.done():
                task.cancel()
        if pending_calls:
            await asyncio.gather(*pending_calls, return_exceptions=True)
    if failures:
        details = "; ".join(f"{code}: {reason}" for code, reason in sorted(failures.items()))
        raise RuntimeError(
            f"Свет и эффекты: не рассчитаны локации ({len(failures)}/{len(pending)}): {details}"
        )
    path = light_store.profiles_path(project)
    reply = f"Свет и эффекты: {len(kept)} локаций, пересчитано {created}, из кэша {reused}"
    logger.info("[#%s] %s: %s", getattr(project, "id", "?"), node_key, reply)
    return NodeResult(reply_text=reply, output_paths=[path])


#: Слова перемещения по месту: если человек «двигается» ими, место обязано смениться.
_LOGIC_DISPLACE_RE = re.compile(
    r"(шаг|подход|подош|подходи|ид[её]т|пош[её]л|проход|переход|отход|отходит|направля|"
    r"пересека|входит|вход[ия]|выходит|спуска|поднима[ею]|возвраща)",
    re.IGNORECASE,
)
#: Слова движения/остановки: рядом с ними обязано быть поле ``движение``.
_LOGIC_MOVE_RE = re.compile(
    r"(останавлив|вста[её]т|встал|подход|подош[её]л|подходи|шаг|ид[её]т|пош[её]л|направля|входит|выход)",
    re.IGNORECASE,
)


def _norm_low(value: Any) -> str:
    return " ".join(str(value or "").split()).strip().lower()


def _logic_problems(
    payload: Any,
    codes: set[str],
    lines: Sequence[Mapping[str, Any]] = (),
    *,
    allow_actorless: bool = True,
) -> list[str]:
    """Код-проверка логики: наследование состояний, речь и входы.

    Главное — позиции не появляются из воздуха: если звено без ``движение``,
    место и поза человека остаются теми же, что в его предыдущем звене. Так
    ловятся «стоял, а в следующем звене остановился» и повторные подходы.
    """
    problems: list[str] = []
    if not isinstance(payload, dict):
        return ["ответ модели — не JSON-объект"]

    state: dict[str, dict[str, Any]] = {}
    initial = payload.get("начальное_состояние")
    if not isinstance(initial, list):
        problems.append("нет начального_состояния")
    elif not initial and not allow_actorless and not payload.get("входы"):
        problems.append("нет начального_состояния")
    else:
        for row in initial:
            if not isinstance(row, dict):
                problems.append("начальное_состояние: строка — не объект")
                continue
            code = str(row.get("код") or "").strip()
            if code not in codes:
                if allow_actorless and not lines:
                    continue
                problems.append(f"начальное_состояние: {code or '—'} нет в реестре")
            place = str(row.get("место") or "").strip()
            pose = str(row.get("поза") or "").strip()
            if not place or not pose:
                problems.append(f"начальное_состояние {code}: нет места или позы")
            if not str(row.get("занятие") or "").strip():
                problems.append(f"начальное_состояние {code}: нет занятия")
            if not isinstance(row.get("держит"), list):
                problems.append(f"начальное_состояние {code}: держит должен быть списком")
            state[code] = {
                "место": place,
                "поза": pose,
                "держит": list(row.get("держит") or []),
            }

    timeline = payload.get("таймлайн")
    if not isinstance(timeline, list) or not timeline:
        problems.append("нет таймлайна")
        return problems[:12]
    # Один предмет — одни руки: почту/письма в начале не разбирают вдвоём-втроём.
    mail_holders = [
        str(row.get("код") or "").strip()
        for row in (payload.get("начальное_состояние") or [])
        if isinstance(row, Mapping)
        and any(
            word in (str(row.get("занятие") or "") + " " + str(row.get("держит") or "")).lower()
            for word in ("почт", "письм", "конверт", "повестк")
        )
    ]
    if len(mail_holders) > 1:
        problems.append(
            "начальное_состояние: почтой одновременно заняты "
            + ", ".join(mail_holders)
            + " — почту разбирает один человек, остальные заняты другим делом"
        )

    entrances = {
        str(row.get("код") or "").strip()
        for row in (payload.get("входы") or [])
        if isinstance(row, dict)
    }
    seen_replies = 0
    for index, row in enumerate(timeline, 1):
        if not isinstance(row, dict):
            problems.append(f"таймлайн {index}: звено — не объект")
            continue
        code = str(row.get("код") or "").strip()
        if code not in codes:
            if allow_actorless and not lines and str(row.get("что_делает") or "").strip():
                continue
            problems.append(f"таймлайн {index}: {code or '—'} нет в реестре")
            continue
        if int(row.get("порядок") or 0) != index:
            problems.append(f"таймлайн {index}: порядок {row.get('порядок')!r}, ожидался {index}")
        what = str(row.get("что_делает") or "").strip()
        cause = str(row.get("причина") or "").strip()
        place = str(row.get("место_после") or "").strip()
        pose = str(row.get("поза_после") or "").strip()
        move = str(row.get("движение") or "").strip()
        entrance = str(row.get("вход") or "").strip()
        if not what:
            problems.append(f"таймлайн {index}: пустое что_делает")
        if not cause:
            problems.append(f"таймлайн {index}: нет причины")
        if not place or not pose:
            problems.append(f"таймлайн {index}: нет места_после или позы_после")
        if not isinstance(row.get("держит_после"), list):
            problems.append(f"таймлайн {index}: держит_после должен быть списком")

        previous = state.get(code)
        if previous is None:
            if not entrance:
                problems.append(
                    f"таймлайн {index}: {code} появляется без входа в поле вход"
                )
            elif entrance and code not in entrances:
                problems.append(f"таймлайн {index}: вход {code} не описан в блоке входы")
        else:
            if not move:
                if place and _norm_low(place) != _norm_low(previous["место"]):
                    problems.append(
                        f"таймлайн {index}: {code} оказался в другом месте без движения — "
                        f"было «{previous['место']}», стало «{place}»"
                    )
                if pose and _norm_low(pose) != _norm_low(previous["поза"]):
                    problems.append(
                        f"таймлайн {index}: {code} сменил позу без движения — "
                        f"было «{previous['поза']}», стало «{pose}»"
                    )
                # Фактическое перемещение проверено по месту и позе выше.
                # Слово «поднимается» может относиться к лифту, а не человеку:
                # одного совпадения глагола недостаточно для отказа сцены.

            elif (
                _norm_low(place) == _norm_low(previous["место"])
                and _norm_low(pose) == _norm_low(previous["поза"])
                and _LOGIC_DISPLACE_RE.search(move)
            ):
                # Жест (поднял руку, развернул лист) места не меняет — это норма.
                # Ошибка только когда «шаг/подход/переход» без смены места.
                problems.append(
                    f"таймлайн {index}: {code} перемещение «{move}» без смены места и позы"
                )
        state[code] = {
            "место": place,
            "поза": pose,
            "держит": list(row.get("держит_после") or []),
        }

        reply = row.get("реплика")
        if reply is not None:
            try:
                number = int(reply)
            except (TypeError, ValueError):
                problems.append(f"таймлайн {index}: реплика {reply!r} — не номер")
                continue
            seen_replies += 1
            if number != seen_replies:
                problems.append(
                    f"таймлайн {index}: реплика {number}, ожидался номер {seen_replies}"
                )
            if lines and seen_replies <= len(lines):
                expected = str(lines[seen_replies - 1].get("кто") or "")
                if code != expected:
                    problems.append(
                        f"таймлайн {index}: реплику {number} говорит {code}, а в речи {expected}"
                    )

    if lines and seen_replies != len(lines):
        problems.append(f"реплик в таймлайне {seen_replies}, а в речи {len(lines)}")

    for row in payload.get("входы") or []:
        if not isinstance(row, dict):
            problems.append("входы: строка — не объект")
            continue
        code = str(row.get("код") or "").strip()
        if code not in codes:
            if allow_actorless and not lines:
                continue
            problems.append(f"входы: {code or '—'} нет в реестре")
        for name in ("откуда", "причина"):
            if not str(row.get(name) or "").strip():
                problems.append(f"входы {code}: нет поля {name}")
    return problems[:14]


def _logic_after_states(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Конечное состояние сцены из последних звеньев таймлайна (пишет код)."""
    state: dict[str, dict[str, Any]] = {}
    for row in payload.get("начальное_состояние") or []:
        if isinstance(row, Mapping):
            code = str(row.get("код") or "").strip()
            if code:
                state[code] = {
                    "место": str(row.get("место") or ""),
                    "поза": str(row.get("поза") or ""),
                    "держит": list(row.get("держит") or []),
                }
    for row in payload.get("таймлайн") or []:
        if not isinstance(row, Mapping):
            continue
        code = str(row.get("код") or "").strip()
        if not code:
            continue
        state[code] = {
            "место": str(row.get("место_после") or ""),
            "поза": str(row.get("поза_после") or ""),
            "держит": list(row.get("держит_после") or []),
        }
    return [
        {"код": code, **state[code]}
        for code in sorted(state)
        if state[code]["место"] or state[code]["поза"]
    ]


def _unwrap_logic(payload: Any) -> Any:
    """Достать логику, если модель завернула её в обёртку ("сцена", "логика"…).

    Длинные сцены модель иногда отдаёт как {"сцена": {...}} или {"логика": {...}};
    тогда код-проверка видит «нет таймлайна» и сцена падает зря.
    """
    def _is_logic(value: Any) -> bool:
        if not isinstance(value, dict):
            return False
        if "таймлайн" in value or "единицы" in value:
            return True
        scenes = value.get("сцены")
        return isinstance(scenes, list) and bool(scenes) and isinstance(scenes[0], dict) and (
            "единицы" in scenes[0] or "таймлайн" in scenes[0]
        )

    if not isinstance(payload, dict) or _is_logic(payload):
        return payload
    for key in ("логика", "сцена", "сцена_логика", "логика_сцены", "данные", "result"):
        value = payload.get(key)
        if _is_logic(value):
            return value
        if (
            isinstance(value, list)
            and value
            and _is_logic(value[0])
        ):
            return value[0]
    for value in payload.values():
        if _is_logic(value):
            return value
    return payload


async def _run_logic(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Шаг 4.5: логика сцены до раскадровки — занятия, входы, мотивы, предметы.

    Пишет ``attrs["логика_сцены"]`` каждой сцены. «Шоты» читают этот блок как
    обязательный вход: каждый кадр продолжает занятие предыдущего, вход опирается
    на источник, поворот — на повод. Без узла шоты придумывают мелочи сами.
    """
    apply = _apply()
    scenes = await apply.load_scenes(session, project)
    if not scenes:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет сцен — сначала «Сцены по плану»"
        )
    registry = _registry_list(await apply.load_characters(session, project))
    character_names = {
        str(row.get("id") or ""): str(row.get("имя") or "")
        for row in registry
        if isinstance(row, Mapping)
    }
    master = _read_master(project, node_key, _BY_KIND["logic"])
    spatial_path = Path(project.data_dir) / "spatial-layout-v1.json"
    spatial_plan = (
        json.loads(spatial_path.read_text(encoding="utf-8"))["plan"]
        if spatial_path.is_file() else {"locations": {}, "scenes": {}}
    )
    # Логика получает не только людей: локации, фоны и предметы уже готовы к
    # этому шагу. Коды и названия кладём в сцену и отдельные реестры, чтобы
    # модель не смешивала одинаковые имена и не придумывала сущности заново.
    scene_dicts = [_scene_dict(frame) for frame in scenes]
    # Пункты «Сцен по плану» — смысловая опора логики. В карточке сцены
    # лежат только их коды (id_плана), поэтому тексты берём из артефакта сцен.
    plan_by_code = dict(_plan_points(project))
    location_rows: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
    for scene in scene_dicts:
        scene.pop("фон", None)
        location, passport = _logic_location_info(scene, spatial_plan)
        location_rows.append((scene, location, passport))
    # Одна физическая локация — одно каноническое имя во всех сценах: модель
    # получает его в ЛОКАЦИЯ.название/РЕЕСТР_ЛОКАЦИЙ, а не полное место с
    # временем, светом и состоянием (иначе одна локация «меняет название»).
    canonical_by_code: dict[str, str] = {}
    for _scene, location, _passport in location_rows:
        code = str(location.get("код") or "").strip()
        name = str(location.get("название") or "").strip()
        if code and name:
            canonical_by_code.setdefault(code, name)
    for scene, location, passport in location_rows:
        code = str(location.get("код") or "").strip()
        if code in canonical_by_code:
            location["название"] = canonical_by_code[code]
        location["паспорт"] = passport
        scene["локация"] = location
        scene["паспорт_локации"] = passport
    locations_registry = _logic_location_registry(scene_dicts, spatial_plan)
    items_registry = _logic_item_registry(project, scene_dicts)
    items_by_name = {
        str(row.get("название") or ""): row.get("код") for row in items_registry
    }
    for scene in scene_dicts:
        scene["персонажи_сцены"] = [
            {
                "код": str(code),
                "имя": character_names.get(str(code), str(code)),
            }
            for code in (scene.get("персонажи") or [])
        ]
        scene["предметы_сцены"] = []
        for raw_item in scene.get("предметы") or []:
            name = str(
                raw_item.get("название") or raw_item.get("name")
                if isinstance(raw_item, Mapping)
                else raw_item
            ).strip()
            if name:
                scene["предметы_сцены"].append(
                    {"код": items_by_name.get(name), "название": name}
                )
    # Повторный прогон: модель обязана переиспользовать коды уже созданных
    # дочерних фонов. Источник — прошлый артефакт scene_logic.json (если он есть).
    existing_children: list[dict[str, Any]] = []
    prior_artifact: Any = None
    try:
        read_artifact = getattr(apply, "read_artifact", None)
        if callable(read_artifact):
            prior_artifact = read_artifact(project, node_key, "scene_logic.json")
            if isinstance(prior_artifact, dict):
                from app.services.plan_cinema.adaptive_semantic import child_backgrounds_from_payload
                existing_children = child_backgrounds_from_payload(prior_artifact)
    except (OSError, ValueError, TypeError, AttributeError):
        existing_children = []
    result: dict[str, Any] = {}
    from app.services.plan_cinema.scene_scope import selected_scene_numbers

    scoped = selected_scene_numbers(project, node_key)
    scope_set = set(scoped) if scoped is not None else None
    if scope_set is not None and isinstance(prior_artifact, dict):
        prior_scenes = prior_artifact.get("сцены")
        if isinstance(prior_scenes, Mapping):
            result.update({str(key): value for key, value in prior_scenes.items()})
    # Отладка одного прогона: PLAN_CINEMA_SCENES="3,4" — считать только эти сцены.
    only = {
        int(part)
        for part in str(os.environ.get("PLAN_CINEMA_SCENES") or "").replace(" ", "").split(",")
        if part.isdigit()
    }
    if only or scope_set is not None:
        logger.warning(
            "[#%s] %s: частичный прогон, сцены %s (scope=%s)",
            getattr(project, "id", "?"), node_key, sorted(scope_set if scope_set is not None else only), sorted(only),
        )
    failed: list[int] = []
    completed: dict[int, dict[str, Any]] = {}
    jobs = []
    for index, (frame, scene) in enumerate(zip(scenes, scene_dicts)):
        number = int(scene["номер"])
        if only and number not in only:
            continue
        if scope_set is not None and number not in scope_set:
            existing = (frame.attrs or {}).get("логика_сцены")
            if isinstance(existing, Mapping) and existing:
                result[str(number)] = dict(existing)
            continue
        existing = (frame.attrs or {}).get("логика_сцены")
        if isinstance(existing, Mapping) and existing:
            completed[number] = dict(existing)
            result[str(number)] = dict(existing)
            # Явный выбор сцены (scene_scope) пересчитывает её заново; остальные
            # сцены остаются как были. Без scope — прежний resume-пропуск.
            if scope_set is None:
                continue
        jobs.append((index, frame, scene))

    async def worker(job):
        index, frame, scene = job
        try:
            speech = _speech_of(frame)
            previous = "нет: это первая сцена"
            if index > 0:
                prev_attrs = scenes[index - 1].attrs or {}
                prev_logic = completed.get(int(scenes[index - 1].number)) or prev_attrs.get("логика_сцены") or {}
                previous = _json({
                    "сцена": prev_attrs.get("сцена"),
                    "после_сцены": prev_logic.get("после_сцены") or prev_attrs.get("конечное_состояние"),
                    "в_следующую_сцену": prev_logic.get("в_следующую_сцену") or "",
                    "статус_контекста": "принятая логика" if prev_logic else "логика ещё не готова; используй только исходный текст",
                })
            if index + 1 < len(scenes):
                next_attrs = scenes[index + 1].attrs or {}
                following = _json({"сцена": next_attrs.get("сцена"), "событие": next_attrs.get("событие")})
            else:
                following = "нет: это последняя сцена"
            plan_bits = "\n".join(
                f"{str(code)}: {plan_by_code[str(code)]}"
                for code in (scene.get("id_плана") or [])
                if str(code) in plan_by_code
            )
            from app.services.plan_cinema.adaptive_semantic import scene_logic
            payload = await scene_logic(
                project, node_key, scene, speech, registry, master, previous, following,
                locations_registry=locations_registry,
                items_registry=items_registry,
                plan_bits=plan_bits,
                existing_children=[
                    row for row in existing_children
                    if scene.get("номер") in (row.get("scene_numbers") or [])
                ],
            )
            return scene, payload, None
        except Exception as exc:
            from app.services.adaptive_batching import is_control_exception
            if is_control_exception(exc):
                raise
            return scene, None, str(exc)

    async def commit(answer):
        scene, payload, error = answer
        if error is not None:
            failed.append(int(scene["номер"]))
            logger.warning("[#%s] %s: сцена %s пропущена — %s", project.id, node_key, scene["номер"], error)
            return False
        await apply.write_scene_attrs(session, project, scene["id"], {"логика_сцены": payload})
        await session.commit()
        result[str(scene["номер"])] = payload
        completed[int(scene["номер"])] = payload

    await _run_in_batches(jobs, worker, commit, size=4, stagger=0.0,
        project_id=project.id, node_key=node_key, label=lambda job: job[2]["номер"],
        commit_as_completed=True, rolling=True,
        accepted_keys=[f"scene:{number}" for number in completed])
    await session.commit()
    artifact = apply.save_artifact(project, node_key, "scene_logic.json", {"сцены": result})
    if failed:
        raise RuntimeError(
            "сцены с ошибками логики: " + ", ".join(str(num) for num in sorted(failed))
        )
    return NodeResult(
        reply_text=f"Логика: сцен {len(result)}, персонажей в кадре — по реестру {len(registry)}",
        output_paths=[artifact],
    )


async def _run_space(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Подробные пространственные кадры по звеньям логики (без Шотов и Камеры)."""
    from app.services.plan_cinema.space_frames import run_space_frames

    return await run_space_frames(session, project, node_key=node_key)


async def _run_shots(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Шаг 5: по сцене → ``attrs["кадры"]`` через apply-ops ``frame_uuid``.

    Если к ноде «Шоты» подведён закадровый текст (ребро от ноды «Закадровый
    текст» на канвасе), включается режим VO: весь текст обязан быть разложен
    по кадрам с темпом 13.5 знака в секунду, сцены соотносятся с кусками
    текста. Без ребра поведение прежнее — кадры без закадра.
    """
    source = _vo().shots_node_vo_source(project, node_key)
    if source is not None:
        return await _run_shots_vo(session, project, node_key=node_key, source=source)
    apply = _apply()
    scenes = await apply.load_scenes(session, project)
    if not scenes:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет сцен — сначала «Сцены по плану»"
        )
    backgrounds = await apply.load_backgrounds(session, project)
    shot_registry = _registry_list(await apply.load_characters(session, project))
    all_ops: list[dict[str, Any]] = []
    problems_total: list[str] = []
    skipped_total: list[str] = []
    # Отладка одного прогона: PLAN_CINEMA_SCENES="1,2" — считать только эти сцены.
    only = {
        int(part)
        for part in str(os.environ.get("PLAN_CINEMA_SCENES") or "").replace(" ", "").split(",")
        if part.isdigit()
    }
    from app.services.plan_cinema.scene_scope import selected_scene_numbers

    scoped = selected_scene_numbers(project, node_key)
    scope_set = set(scoped) if scoped is not None else None
    if only:
        # Частичный прогон — отладочный: его лестницу не записываем, иначе
        # остальные сцены остались бы без кадров.
        logger.warning("[#%s] %s: частичный прогон, сцены %s", getattr(project, "id", "?"), node_key, sorted(only))
    from app.services.plan_cinema.spatial_planning import plan_problems

    spatial_path = Path(project.data_dir) / "spatial-layout-v1.json"
    if not spatial_path.is_file():
        raise RuntimeError("Сначала запусти ноду «Локации»: пространственный план отсутствует")
    spatial_plan = json.loads(spatial_path.read_text(encoding="utf-8"))["plan"]
    spatial_issues = plan_problems(spatial_plan, [_scene_dict(frame) for frame in scenes])
    if spatial_issues:
        raise RuntimeError("Некорректный результат ноды «Локации»: " + str(spatial_issues))
    location_states: dict[str, Any] = {}
    jobs: list[dict[str, Any]] = []
    scene_order: dict[str, int] = {}
    accepted_scene_keys: list[str] = []
    for frame in scenes:
        scene = _scene_dict(frame)
        binding = spatial_plan["scenes"][str(scene["номер"])]
        scene["паспорт_локации"] = spatial_plan["locations"][binding["location_id"]]
        if only and int(scene["номер"]) not in only:
            continue
        attrs = getattr(frame, "attrs", None) or {}
        existing_kadry = attrs.get("кадры")
        if scope_set is not None and int(scene["номер"]) not in scope_set:
            # Точечный пересчёт сцены: остальные кадры не трогаем, но сохраняем
            # в артефакте и в accepted-наборе, чтобы нода закрылась целиком.
            if isinstance(existing_kadry, list) and existing_kadry:
                all_ops.append({"frame_uuid": scene["id"], "fields": {"кадры": existing_kadry}})
                scene_order[scene["id"]] = int(scene["номер"])
                accepted_scene_keys.append(f"scene:{scene['id']}")
            continue
        logic = attrs.get("логика_сцены") or {}
        units_mode = shot_inputs.is_units_logic(logic)
        if not units_mode and isinstance(existing_kadry, list) and existing_kadry:
            # Продолжение после обрыва не пересчитывает готовую сцену: её кадры
            # уже лежат в БД и попадают в итоговый результат как есть.
            all_ops.append({"frame_uuid": scene["id"], "fields": {"кадры": existing_kadry}})
            scene_order[scene["id"]] = int(scene["номер"])
            accepted_scene_keys.append(f"scene:{scene['id']}")
            continue
        speech = _speech_of(frame)
        # «Фоны» идут ПОСЛЕ «Шотов» (фон собирается из кадров), поэтому на
        # первом прогоне карточки ещё нет. Это не ошибка: кадры строятся от
        # места сцены, код фона проставит нода «Фоны».
        background = backgrounds.get(scene["фон"]) or _background_placeholder(scene)
        space: list[dict[str, Any]] | None = None
        if units_mode:
            try:
                logic = shot_inputs.prepare_shots_logic(logic, speech)
                space = shot_inputs.space_cards_for_scene(
                    attrs.get(shot_inputs.SPACE_ATTR), logic
                )
            except shot_inputs.ShotInputError as exc:
                raise RuntimeError(
                    f"#{getattr(project, 'id', '?')} {node_key}: сцена {scene['номер']} — {exc}"
                ) from exc
        job: dict[str, Any] = {
            "scene": scene, "speech": speech, "background": background, "logic": logic,
        }
        if units_mode:
            job.update({"units_mode": True, "space": space})
        jobs.append(job)

    async def _ask_scene(job: dict[str, Any]) -> dict[str, Any]:
        """Последовательные пачки до двух звеньев с сохранением принятых частей."""
        import hashlib

        scene, speech, background = job["scene"], job["speech"], job["background"]
        units_mode = bool(job.get("units_mode"))
        binding = spatial_plan["scenes"][str(scene["номер"])]
        scene["начальное_состояние"] = location_states.get(binding["location_id"], binding["initial_state"])
        payload = {
            "version": "shots-sparse-visible-beginning-v11", "scene": scene, "speech": speech,
            "background": background, "registry": shot_registry, "logic": job.get("logic") or {},
            "model_choice": node_llm_choice(project, node_key),
            "master": _read_master(project, node_key, _shots_spec(units_mode)),
        }
        if units_mode:
            payload["space"] = job.get("space") or []
        source_key = hashlib.sha256(_json(payload).encode("utf-8")).hexdigest()
        checkpoint = Path(project.data_dir) / "shots-received" / f"scene-{scene['номер']:03d}-{source_key}.json"
        if checkpoint.is_file():
            saved = json.loads(checkpoint.read_text(encoding="utf-8"))
            if saved.get("complete") is True and saved.get("source_key") == source_key:
                from app.services.plan_cinema.adaptive_shots import validate_scene_shots

                saved_rows = saved.get("кадры", [])
                saved_scene = {**scene, "начальное_состояние": saved["initial_state"]}
                issues = validate_scene_shots(saved_rows, saved_scene, speech,
                    registry=shot_registry, logic=job.get("logic") or {})
                if not issues:
                    scene["начальное_состояние"] = saved["initial_state"]
                    return {**job, "attempt": _ShotAttempt(saved_rows, [])}
        from app.services.plan_cinema.adaptive_shots import generate_scene_shots
        from app.services.shot_stream_context import shot_stream

        with shot_stream(checkpoint.with_suffix("")):
            attempt = await generate_scene_shots(
                project, node_key, scene, speech, background, registry=shot_registry,
                logic=job.get("logic") or {},
                **({"space": job.get("space")} if units_mode else {}),
            )
        from app.services.plan_cinema.shot_state import compact_shots

        attempt = _ShotAttempt(compact_shots(attempt.kadry, scene["начальное_состояние"]), [])
        checkpoint.parent.mkdir(parents=True, exist_ok=True)
        temporary = checkpoint.with_suffix(".tmp")
        temporary.write_text(_json({"complete": True, "source_key": source_key,
                                   "initial_state": scene["начальное_состояние"], "кадры": attempt.kadry}), encoding="utf-8")
        temporary.replace(checkpoint)
        apply.save_artifact(project, node_key,
            f"shots-scene-{scene['номер']:03d}-candidate.json",
            {"scene": scene, "speech": speech, "кадры": attempt.kadry, "status": "generated"},
        )
        return {**job, "attempt": _ShotAttempt(attempt.kadry, [])}

    async def _commit(answer: dict[str, Any]) -> bool | None:
        scene = answer["scene"]
        attempt = answer.get("attempt")
        if attempt is None:
            raise RuntimeError(f"Сцена {scene['номер']}: пространственная приёмка не завершена — {answer.get('skip_reason')}")
        scene_kadry, problems = attempt.kadry, list(attempt.problems)
        if problems:
            problems_total.extend(problems)
            return False
        # Лестницу кадров сцены пишем точной заменой: обычный apply-ops склеивает
        # новую лестницу со старой и оставляет «хвост» от прошлого прогона
        # (например кадр без промта картинки), а гейт потом падает на нём.
        from app.services.plan_cinema.shot_state import compact_shots, hydrate_shots

        if answer.get("units_mode"):
            try:
                from app.services.plan_cinema import shot_inputs
                scene_kadry = shot_inputs.add_variant_appearances(
                    scene_kadry,
                    shot_registry,
                    answer.get("logic") or {},
                    answer.get("space") or [],
                )
            except Exception as exc:  # noqa: BLE001 - ремонтный adapter не должен валить сцену
                logger.warning(
                    "[#%s] %s: сцена %s — appearance-варианты не нормализованы: %s",
                    getattr(project, "id", "?"), node_key, scene.get("номер"), exc,
                )
        scene_kadry = compact_shots(scene_kadry, scene["начальное_состояние"])
        for row in scene_kadry:
            for alias in ("номер", "говорит", "реплика"):
                row.pop(alias, None)
        for row in scene_kadry:
            row.pop("промт_картинки", None)
        if not scene_kadry:
            raise RuntimeError(f"Сцена {scene['номер']}: пустая пространственная лестница")
        location_id = scene["паспорт_локации"]["id"]
        last_space = scene_kadry[-1].get("пространство")
        if not isinstance(last_space, dict):
            raise RuntimeError(
                f"Сцена {scene['номер']}: последний кадр без пространственного блока"
            )
        location_states[location_id] = hydrate_shots(scene_kadry, scene["начальное_состояние"])[-1]["пространство"]["state"]
        # Частичный прогон (PLAN_CINEMA_SCENES) по умолчанию только считает:
        # так отладка не затирает кадры остальных сцен. Но когда частичным
        # прогоном добивают недостающие сцены, писать надо — иначе результат
        # теряется в чекпоинтах.
        partial_write = os.environ.get("PLAN_CINEMA_PARTIAL_WRITE") == "1"
        if not only or partial_write:
            await apply.write_scene_attrs(
                session, project, scene["id"], {
                    "кадры": scene_kadry,
                    "паспорт_локации": scene["паспорт_локации"],
                    "начальное_состояние": scene["начальное_состояние"],
                    "конечное_состояние": location_states[location_id],
                }
            )
        all_ops.append({"frame_uuid": scene["id"], "fields": {"кадры": scene_kadry}})
        await session.commit()

    size, stagger = 4, 0.0
    logger.info(
        "[#%s] %s: сцен %s, запуск следующей каждые %.1f с без лимита активных сцен",
        getattr(project, "id", "?"),
        node_key,
        len(jobs),
        5.0,
    )
    if jobs or accepted_scene_keys:
        await _run_in_batches(
            jobs,
            _ask_scene,
            _commit,
            size=size,
            stagger=stagger,
            project_id=getattr(project, "id", "?"),
            node_key=node_key,
            label=lambda job: job["scene"]["номер"],
            commit_as_completed=True,
            launch_interval=5.0,
            accepted_keys=accepted_scene_keys,
        )
    for job in jobs:
        scene_order.setdefault(job["scene"]["id"], int(job["scene"]["номер"]))
    all_ops.sort(key=lambda op: scene_order.get(op["frame_uuid"], 0))
    problems_total.extend(skipped_total)
    if problems_total:
        debug_path = Path(project.data_dir) / "excel_gpt_uploads" / node_key / "shots_fail.json"
        try:
            debug_path.parent.mkdir(parents=True, exist_ok=True)
            debug_path.write_text(
                json.dumps(
                    {"проблемы": problems_total, "ops": all_ops},
                    ensure_ascii=False,
                    indent=1,
                ),
                encoding="utf-8",
            )
        except OSError:
            logger.exception("[#%s] %s: не удалось сохранить shots_fail.json",
                             getattr(project, "id", "?"), node_key)
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: кадры не прошли код-валидатор — "
            f"{json.dumps(problems_total[:8], ensure_ascii=False)}"
        )
    if not all_ops:
        raise RuntimeError(f"#{getattr(project, 'id', '?')} {node_key}: нет ни одного кадра")
    # Отладочный shots_fail.json от прерванных прогонов больше не нужен: его
    # таблица в «Результатах» дублировала кадры успешного прогона.
    stale_fail = Path(project.data_dir) / "excel_gpt_uploads" / node_key / "shots_fail.json"
    try:
        stale_fail.unlink(missing_ok=True)
    except OSError:
        logger.debug("[#%s] %s: shots_fail.json не удалился", getattr(project, "id", "?"), node_key)
    path = apply.save_artifact(project, node_key, ARTIFACT_SHOTS, {"ops": all_ops})
    kadrov = sum(len(op["fields"]["кадры"]) for op in all_ops)
    reply = f"шоты: сцен {len(all_ops)}, кадров {kadrov}"
    if skipped_total:
        logger.warning(
            "[#%s] %s: сцены без кадров — %s",
            getattr(project, "id", "?"),
            node_key,
            "; ".join(skipped_total[:8]),
        )
        reply += f"; сцен без ответа модели {len(skipped_total)}"
    return NodeResult(reply_text=reply, output_paths=[path])


def _backgrounds_input(
    scenes: Sequence[Mapping[str, Any]],
    kadry_by_scene: Mapping[str, Sequence[Mapping[str, Any]]],
    plan_by_code: Mapping[str, str],
) -> dict[str, Any]:
    """Вход ноды «Фоны»: кадры всех сцен, сгруппированные по сценам.

    Модель получает раскадровку (что и где снято), а не места сцен: правил
    объединения в промте, группирует она. Код считает ключи локаций и число
    кадров — по ним проверяются порог повторяемости и связь «сцена → фон».
    """
    rows: list[dict[str, Any]] = []
    keys: dict[int, str] = {}
    frames: dict[int, int] = {}
    total = 0
    for scene in scenes:
        number = int(scene.get("номер") or 0)
        kadry = [
            row
            for row in (kadry_by_scene.get(str(scene.get("id") or "")) or [])
            if isinstance(row, Mapping)
        ]
        keys[number] = _scene_location_key(scene, plan_by_code)
        frames[number] = len(kadry)
        total += len(kadry)
        rows.append(
            {
                "сцена": number,
                "место": _flat_text(scene.get("место")),
                "исключить_из_фона": [
                    _flat_text(item) for item in (scene.get("фон_исключить") or [])
                ],
                "кадров": len(kadry),
                # Первые четыре ракурса кадров сцены: из них код соберёт лист
                # фона 2×2 (квадрант 1 → кадр 1 … квадрант 4 → кадр 4). Сама
                # модель ракурсы не выбирает и в промт не пишет.
                "ракурсы": [_flat_text(kadr.get("ракурс")) for kadr in kadry[:4]],
                "кадры": [
                    {
                        "id": _flat_text(kadr.get("id")),
                        "порядок": kadr.get("порядок"),
                        "план": _flat_text(kadr.get("план")),
                        "ракурс": _flat_text(kadr.get("ракурс")),
                        "высота": _flat_text(kadr.get("высота")),
                        # «кто и где» — одно поле новой раскадровки; старое
                        # разбиение на «кто»/«где» поддерживаем как есть.
                        "где": _flat_text(kadr.get("где") or kadr.get("кто_где")),
                        "кто_где": _flat_text(kadr.get("кто_где")),
                        "место": _flat_text(kadr.get("место")),
                        "фон": _flat_text(kadr.get("фон")),
                        "действие": _flat_text(kadr.get("действие")),
                        "кто": _flat_text(kadr.get("кто")),
                    }
                    for kadr in kadry
                ],
            }
        )
    return {"сцены": rows, "keys": keys, "frames": frames, "frames_total": total}


def _assign_backgrounds(
    cards: Any,
    *,
    scene_keys: Mapping[int, str],
    scene_frames: Mapping[int, int],
) -> dict[str, Any]:
    """Разобрать ответ модели: карточки фонов и код фона каждой сцены.

    Правила ``plan_backgrounds.md``: карточка — только на повторяющуюся
    локацию; кадры одной сцены с одной локацией — один фон; продолжение и
    возврат к прежнему месту берут прежний код (второй ``Entity`` не нужен).

    Возвращает ``{"cards", "code_by_scene", "dropped", "warnings", "problems",
    "frames_by_key", "expected_keys"}``.
    """
    empty: dict[str, Any] = {
        "cards": [],
        "code_by_scene": {},
        "dropped": [],
        "warnings": [],
        "problems": [],
        "frames_by_key": {},
        "expected_keys": 0,
    }
    if not isinstance(cards, list):
        empty["problems"] = ["ответ без списка «фоны»"]
        return empty
    problems: list[str] = []
    dropped: list[str] = []
    warnings: list[str] = []
    code_by_scene: dict[int, str] = {}
    kept: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    for index, raw in enumerate(cards, 1):
        if not isinstance(raw, Mapping):
            problems.append(f"фон #{index}: элемент не объект")
            continue
        code = str(raw.get("id") or "").strip().lower()
        if not _BACKGROUND_CODE_RE.match(code):
            problems.append(f"фон #{index}: id {code!r} не по формату f0N (например, f01)")
            continue
        if code in seen_codes:
            problems.append(f"фон {code}: код повторяется")
            continue
        place = " ".join(str(raw.get("место") or "").split())
        if not place:
            problems.append(f"фон {code}: пустое «место»")
            continue
        raw_numbers = raw.get("сцены")
        if not isinstance(raw_numbers, list) or not raw_numbers:
            problems.append(f"фон {code}: пустой «сцены» — перечисли сцены этого фона")
            continue
        numbers: list[int] = []
        unknown: list[Any] = []
        for value in raw_numbers:
            try:
                number = int(value)
            except (TypeError, ValueError):
                unknown.append(value)
                continue
            if number not in scene_keys:
                unknown.append(value)
            elif number not in numbers:
                numbers.append(number)
        if unknown:
            problems.append(f"фон {code}: сцен {unknown[:6]} нет во входе")
            continue
        if not numbers:
            problems.append(f"фон {code}: пустой «сцены» после разбора")
            continue
        duplicates = [number for number in numbers if number in code_by_scene]
        if duplicates:
            problems.append(f"сцены {duplicates[:6]} указаны в двух фонах")
            continue
        card_frames = sum(scene_frames.get(number, 0) for number in numbers)
        if card_frames < BACKGROUND_MIN_FRAMES:
            dropped.append(
                f"{code}: {card_frames} кадр(ов) — одиночное место, карточка не заводится"
            )
            continue
        card_keys = {scene_keys[number] for number in numbers}
        if len(card_keys) > 1:
            # Место в текстах разошлось («двор» / «тот же двор»), а модель
            # объединила кадры в один фон. Ключ — эвристика по тексту, поэтому
            # это не отказ шага, а предупреждение: семантику решила модель.
            warnings.append(
                f"фон {code}: сцены разных мест {sorted(card_keys)} — "
                "объединены моделью в один фон"
            )
        for number in numbers:
            code_by_scene[number] = code
        seen_codes.add(code)
        kept.append({**dict(raw), "id": code, "место": place, "сцены": list(numbers)})
    # Одна локация — один фон. Модель иногда заводит на одно место две карточки
    # (разбила кадры по подместам или по времени). Это не повод падать: вторую
    # склеиваем в первую и переводим её сцены на первый код — ровно то, что
    # сделал бы человек, увидев два фона одного места.
    kept_by_key: dict[str, dict[str, Any]] = {}
    merged_kept: list[dict[str, Any]] = []
    for card in kept:
        key = scene_keys.get(card["сцены"][0], "")
        target = kept_by_key.get(key) if key else None
        if target is not None:
            target["сцены"] = sorted({*target["сцены"], *card["сцены"]})
            for number in card["сцены"]:
                code_by_scene[number] = target["id"]
            warnings.append(
                f"локация {key!r}: карточки {card['id']} и {target['id']} "
                "описывают одно место — склеены в один фон"
            )
            continue
        if key:
            kept_by_key[key] = card
        merged_kept.append(card)
    kept = merged_kept
    key_code: dict[str, str] = {}
    for number in sorted(code_by_scene):
        key = scene_keys.get(number, "")
        code = code_by_scene[number]
        if key:
            key_code[key] = code
    # Продолжение/возврат: сцена без кода, но её локация уже имеет код, — берём
    # прежний фон, второй Entity не создаём.
    for number in sorted(scene_keys):
        if number in code_by_scene:
            continue
        inherited = key_code.get(scene_keys[number])
        if inherited:
            code_by_scene[number] = inherited
    frames_by_key: dict[str, int] = {}
    for number, key in scene_keys.items():
        frames_by_key[key] = frames_by_key.get(key, 0) + scene_frames.get(number, 0)
    expected_keys = {
        key: count for key, count in frames_by_key.items() if count >= BACKGROUND_MIN_FRAMES
    }
    for key in sorted(expected_keys):
        if key in key_code:
            continue
        numbers = sorted(number for number, value in scene_keys.items() if value == key)
        problems.append(
            f"локация {key!r} встречается {expected_keys[key]} раз(а) в кадрах, "
            f"но фона нет (сцены {numbers})"
        )
    return {
        "cards": kept,
        "code_by_scene": code_by_scene,
        "dropped": dropped,
        "warnings": warnings,
        "problems": problems,
        "frames_by_key": frames_by_key,
        "expected_keys": len(expected_keys),
    }


def _card_angles(
    scenes: Sequence[Mapping[str, Any]],
    kadry_by_scene: Mapping[str, Sequence[Mapping[str, Any]]],
    code_by_scene: Mapping[int, str],
) -> dict[str, list[dict[str, Any]]]:
    """Кадры-панели листа каждого фона: первые четыре кадра по порядку сцен.

    Квадрант 1 = первый кадр фона, квадрант 4 = четвёртый. Кадры 5+ в лист не
    попадают, недостающие панели заполняет общий вид (см. ``compose_sheet_prompt``).
    Отдаём не только ракурс, но и всё, из чего строится вид панели: крупность,
    высота камеры и что видно из декорации в этом кадре.
    """
    out: dict[str, list[dict[str, Any]]] = {}
    for scene in scenes:
        number = int(scene.get("номер") or 0)
        code = str(code_by_scene.get(number) or "").strip()
        if not code:
            continue
        bucket = out.setdefault(code, [])
        if len(bucket) >= 4:
            continue
        rows = kadry_by_scene.get(str(scene.get("id") or "")) or []
        for row in rows:
            if len(bucket) >= 4:
                break
            bucket.append(
                {
                    "id": str(row.get("id") or ""),
                    "ракурс": str(row.get("ракурс") or ""),
                    "высота": str(row.get("высота") or ""),
                    "план": str(row.get("план") or ""),
                }
            )
    return out


def _card_sheet_views(
    cards: Sequence[Mapping[str, Any]],
    frames_by_code: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, list[str]]:
    """Вид каждой панели листа: английский текст модели, иначе — ракурс кадра.

    Модель пишет в карточке поле ``кадры_листа``: по записи на кадр этого фона
    (``кадр`` — id из входа, ``вид`` — что видит камера локации без людей).
    Код ставит записи в жёсткий порядок панелей: квадрант 1 → первый кадр фона,
    квадрант 4 → четвёртый. Записи нет — панель получает вид по ракурсу кадра
    (``front view`` и т.п.), чтобы лист не остался пустым.
    """
    from app.services.plan_cinema.backgrounds_render import angle_en

    out: dict[str, list[str]] = {}
    for card in cards:
        if not isinstance(card, Mapping):
            continue
        code = str(card.get("id") or "").strip()
        frames = list(frames_by_code.get(code) or [])
        if not frames:
            continue
        by_shot: dict[str, str] = {}
        raw = card.get("кадры_листа")
        if isinstance(raw, list):
            for entry in raw:
                if not isinstance(entry, Mapping):
                    continue
                shot_id = str(entry.get("кадр") or "").strip()
                text = " ".join(str(entry.get("вид") or "").split())
                if shot_id and text:
                    by_shot[shot_id] = text
        views: list[str] = []
        for frame in frames[:4]:
            shot_id = str(frame.get("id") or "")
            views.append(by_shot.get(shot_id) or angle_en(frame.get("ракурс")))
        if views:
            out[code] = views
    return out


async def _run_backgrounds(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Шаг 6: кадры всех сцен → Entity(background) f0N + код фона кадру и сцене.

    Вход — ШОТЫ (``attrs["кадры"]``), а не места сцен: объединение кадров в
    локации и порог повторяемости — правила промта ``plan_backgrounds``.
    Код проверяет форму ответа, пиннит код на каждую сцену и на каждый её кадр
    (``фон_код``) и терпит одиночные места без карточки.
    """
    selected_master = _read_master(project, node_key, _BY_KIND["backgrounds"])
    if selected_master.startswith("# Агент: фоны — backgrounds-v2"):
        from app.services.plan_cinema.scene_scope import selected_scene_numbers
        from app.services.plan_cinema.semantic_node_batches import backgrounds_v2

        return await backgrounds_v2(
            session, project, node_key=node_key, master=selected_master,
            scene_numbers=selected_scene_numbers(project, node_key),
        )
    from app.services.plan_cinema.scene_scope import selected_scene_numbers

    if selected_scene_numbers(project, node_key) is not None:
        raise RuntimeError("Выбор сцен требует backgrounds-v2, legacy-планировщик запрещён")
    apply = _apply()
    gates = _gates()
    scenes = await apply.load_scenes(session, project)
    if not scenes:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет сцен — сначала «Сцены по плану»"
        )
    scene_dicts = [_scene_dict(frame) for frame in scenes]
    for frame, scene in zip(scenes, scene_dicts, strict=False):
        scene["фон_исключить"] = list((frame.attrs or {}).get("фон_исключить") or [])
    plan_by_code = dict(_plan_points(project))
    kadry_by_scene: dict[str, list[dict[str, Any]]] = {}
    for frame, scene in zip(scenes, scene_dicts, strict=False):
        kadry_by_scene[str(scene["id"])] = _frames_of(frame)
    if not any(kadry_by_scene.values()):
        # Кадры могли остаться только в артефакте «Шотов» (упал коммит).
        artifact = _shots_artifact_kadry(project, node_key)
        if artifact:
            kadry_by_scene = {
                scene_id: list(artifact.get(scene_id, []))
                for scene_id in kadry_by_scene
            }
    # Место сцены: карточка → шапка плана → место кадров → «кто и где» кадра →
    # текст сцены. Новое разбиение по плану отдельного «места» в карточке не
    # держит: место живёт в кадрах и в тексте сцены, а у кадра «где» слито с
    # «кто» в одно поле. Поэтому «пустое место» — не повод ронять шаг.
    for scene in scene_dicts:
        rows = kadry_by_scene.get(str(scene["id"])) or []
        place = " ".join(str(scene.get("место") or "").split())
        if not place:
            place = _plan_location(
                plan_by_code, [str(code) for code in scene.get("id_плана") or []]
            )
        if not place:
            place = next(
                (
                    " ".join(str(row.get("место") or "").split())
                    for row in rows
                    if " ".join(str(row.get("место") or "").split())
                ),
                "",
            )
        if not place:
            place = next(
                (
                    " ".join(str(row.get("кто_где") or row.get("где") or "").split())
                    for row in rows
                    if " ".join(str(row.get("кто_где") or row.get("где") or "").split())
                ),
                "",
            )
        if not place:
            place = " ".join(str(scene.get("сцена") or "").split())
        if not place:
            raise RuntimeError(
                f"#{getattr(project, 'id', '?')} {node_key}: у сцены {scene['номер']} "
                "пустое место — ни в карточке, ни в плане, ни в кадрах"
            )
        scene["место"] = place
    kadrov = sum(len(rows) for rows in kadry_by_scene.values())
    if not kadrov:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет кадров — сначала «Шоты»"
        )
    built = _backgrounds_input(scene_dicts, kadry_by_scene, plan_by_code)
    master = _read_master(project, node_key, _BY_KIND["backgrounds"])
    from app.services.plan_cinema.semantic_node_batches import legacy_backgrounds

    assigned = await legacy_backgrounds(project, node_key, master, built)
    for note in assigned["dropped"]:
        logger.warning("[#%s] %s: %s", getattr(project, "id", "?"), node_key, note)
    for note in assigned["warnings"]:
        logger.info("[#%s] %s: %s", getattr(project, "id", "?"), node_key, note)
    cards = assigned["cards"]
    # Лист фона 2×2: в ``промт`` карточки код дописывает блок из четырёх панелей.
    # Порядок жёсткий: квадрант 1 = первый кадр фона … квадрант 4 = четвёртый.
    # Текст панели пишет модель в ``кадры_листа`` — что перед камерой и на чём
    # акцент; код только ставит записи по местам и снимает служебное поле.
    angles_by_code = _card_angles(scene_dicts, kadry_by_scene, assigned["code_by_scene"])
    if cards:
        from app.services.plan_cinema.backgrounds_render import compose_sheet_prompt

        views_by_code = _card_sheet_views(cards, angles_by_code)
        for card in cards:
            code = str(card.get("id") or "").strip()
            base = str(card.get("промт") or "").strip()
            views = views_by_code.get(code) or []
            card.pop("кадры_листа", None)
            if not base or not views:
                continue  # кадры без ракурсов (старые данные) — промт не трогаем
            card["промт"] = compose_sheet_prompt(base, views)
            logger.info(
                "[#%s] %s: фон %s — панели 1-4 из кадров %s, у каждой свой вид",
                getattr(project, "id", "?"),
                node_key,
                code,
                [str(frame.get("id") or "") for frame in angles_by_code.get(code) or []],
            )
        await apply.write_entities(session, project, backgrounds=cards)
    ops: list[dict[str, Any]] = []
    patched_by_scene: dict[str, list[dict[str, Any]]] = {}
    for scene in scene_dicts:
        code = str(assigned["code_by_scene"].get(int(scene["номер"]), "") or "")
        scene["фон"] = code
        ops.append({"frame_uuid": scene["id"], "fields": {"фон": code}})
        rows = kadry_by_scene.get(str(scene["id"])) or []
        if rows:
            patched_by_scene[str(scene["id"])] = [
                {**dict(row), "фон_код": code} for row in rows
            ]
    await apply.apply_plan_ops(session, project, ops)
    for scene_id, patched in patched_by_scene.items():
        await apply.write_scene_attrs(session, project, scene_id, {"кадры": patched})
    problems = gates.background_ref_problems(
        scene_dicts,
        await apply.load_backgrounds(session, project),
    )
    if problems:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: R-BG-REF fail — "
            f"{json.dumps(problems[:8], ensure_ascii=False)}"
        )
    # Текстовая нода владеет карточками и ссылками, но не PNG.
    # Генерацию изображений запускает только отдельная нода backgrounds.
    from app.services.plan_cinema.backgrounds_render import prune_backgrounds

    # Перезапуск «Фонов» пишет новый комплект локаций: коды прошлого прогона
    # (f10…f16) обязаны уходить с учёта вместе с артефактами и PNG, иначе в
    # реестре и «Результатах» висят промты и картинки старой группировки.
    pruned = await prune_backgrounds(
        session, project, [str(card.get("id") or "") for card in cards]
    )
    if pruned["archived"] or pruned["artifacts_removed"] or pruned["files_removed"]:
        logger.info(
            "[#%s] %s: старые фоны сняты с учёта — карточек %s, артефактов %s, PNG %s",
            getattr(project, "id", "?"),
            node_key,
            pruned["archived"],
            pruned["artifacts_removed"],
            pruned["files_removed"],
        )

    without_card = sum(
        1
        for scene in scene_dicts
        if not assigned["code_by_scene"].get(int(scene["номер"]))
    )
    reply = (
        f"фоны: сцен {len(scene_dicts)}, кадров {kadrov}, фонов {len(cards)} "
        f"(повторяющихся локаций {assigned['expected_keys']}), "
        f"лист 2×2: ракурсов {sum(len(v) for v in angles_by_code.values())}, "
        f"сцен без карточки {without_card}, R-BG-REF pass"
    )
    return NodeResult(reply_text=reply)


async def _run_qc(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Шаг 7: семантический QC сцены; VO-правила не применяются (vo_mode=False).

    Один проход по всем сценам. Автоматический ремонт кадров и повторный
    проход отключены (2026-11-17): ремонт ухудшал результат (54 → 81
    замечание), а нода всё равно падала. Теперь QC — чистый отчёт:
    вердикты и замечания в qc_report.json, нода всегда завершается успешно.
    """
    result, verdicts, violations_total = await _qc_pass(session, project, node_key=node_key)
    failed = [row for row in verdicts if row["verdict"] == "fail"]
    path = result
    warn = [row for row in verdicts if row["verdict"] == "warn"]
    if failed:
        # Не валим ноду: замечания QC — материал для правок, а не отказ шага.
        # Вердикты и список нарушений уже в qc_report.json; в ответе — сводка.
        codes = sorted({str(v.get("code") or "?") for v in violations_total})
        logger.error(
            "[#%s] %s: QC fail в сценах %s — коды %s, замечаний %s (нода не валится)",
            getattr(project, "id", "?"),
            node_key,
            [row["номер"] for row in failed],
            codes,
            len(violations_total),
        )
    return NodeResult(
        reply_text=(
            f"QC: сцен {len(verdicts)}, pass {sum(1 for v in verdicts if v['verdict'] == 'pass')}, "
            f"warn {len(warn)}, fail {len(failed)}, замечаний {len(violations_total)}"
        ),
        output_paths=[path],
    )


async def _qc_pass(
    session: Any, project: Any, *, node_key: str
) -> tuple[Path, list[dict[str, Any]], list[dict[str, Any]]]:
    """Один проход QC по всем сценам: (файл отчёта, вердикты, нарушения)."""
    apply = _apply()
    scenes = await apply.load_scenes(session, project)
    if not scenes:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет сцен — сначала «Сцены по плану»"
        )
    characters = await apply.load_characters(session, project)
    backgrounds = await apply.load_backgrounds(session, project)
    master = _read_master(project, node_key, _BY_KIND["qc"])
    # Режим VO: в кадрах есть «закадр», и QC не должен считать его нарушением.
    vo_source = _vo().shots_node_vo_source(project, _BY_KIND["shots"].node_id)
    verdicts: list[dict[str, Any]] = []
    violations_total: list[dict[str, Any]] = []
    jobs: list[dict[str, Any]] = []
    for index, frame in enumerate(scenes):
        scene = _scene_dict(frame)
        speech = _speech_of(frame)
        kadry = _frames_of(frame)
        mechanical = _shot_mechanics(
            kadry, vo_mode=vo_source is not None, scene=scene
        )
        neighbour_prev = _scene_dict(scenes[index - 1]) if index > 0 else None
        neighbour_next = _scene_dict(scenes[index + 1]) if index + 1 < len(scenes) else None
        prompt = _render(
            master,
            сцена=_json(scene),
            речь=_json(speech),
            кадры=_json(kadry),
            реестр_персонажи=_json(_registry_list(characters)),
            реестр_фоны=_json([backgrounds[code] for code in sorted(backgrounds)]),
            механические_нарушения=_json(mechanical),
            соседи=_json({"предыдущая": neighbour_prev, "следующая": neighbour_next}),
        )
        if vo_source is not None:
            prompt += VO_QC_NOTE
        jobs.append({"scene": scene, "prompt": prompt})

    async def _ask_scene(job: dict[str, Any]) -> dict[str, Any]:
        payload = await _ask_json(
            project, node_key, job["prompt"], "Вердикт QC этой сцены."
        )
        return {**job, "payload": payload}

    async def _commit(answer: dict[str, Any]) -> None:
        scene, payload = answer["scene"], answer["payload"]
        qc = payload.get("qc")
        if not isinstance(qc, dict):
            raise RuntimeError(
                f"#{getattr(project, 'id', '?')} {node_key}: сцена {scene['номер']} — "
                "ответ без «qc»"
            )
        verdict = str(qc.get("verdict") or "")
        if verdict not in ("pass", "warn", "fail"):
            raise RuntimeError(
                f"#{getattr(project, 'id', '?')} {node_key}: сцена {scene['номер']} — "
                f"недопустимый verdict {verdict!r}"
            )
        violations = [row for row in qc.get("violations") or [] if isinstance(row, dict)]
        # Стык двух сцен — не ошибка кадра: правится раскадровкой соседей, а не
        # этой нодой. Такие замечания остаются в отчёте как warn с рецептом.
        codes = {str(row.get("code") or "") for row in violations}
        if verdict == "fail" and codes and codes <= _CROSS_SCENE_CODES:
            verdict = "warn"
        for row in violations:
            violations_total.append({"сцена": scene["номер"], **row})
        verdicts.append(
            {"номер": scene["номер"], "verdict": verdict,
             "violations": violations, "fixes": qc.get("fixes") or [],
             "issues": qc.get("issues") or []}
        )

    size, stagger = _parallel_limits()
    logger.info(
        "[#%s] %s: сцен %s, пачка %s, пауза %.1f с",
        getattr(project, "id", "?"),
        node_key,
        len(jobs),
        size,
        stagger,
    )
    await _run_in_batches(
        jobs,
        _ask_scene,
        _commit,
        size=size,
        stagger=stagger,
        project_id=getattr(project, "id", "?"),
        node_key=node_key,
        label=lambda job: job["scene"]["номер"],
        rolling=True,
    )
    path = apply.save_artifact(
        project,
        node_key,
        ARTIFACT_QC,
        {"сцены": verdicts, "механические": True},
    )
    return Path(path), verdicts, violations_total


def _fix_cards_problems(kadry_in: Sequence[Any], cards: Any) -> list[str]:
    """Что не так с карточками из ответа модели правок.

    Нода правит только ``промт_картинки``; всё, что меняет раскадровку
    (число, порядок, id), — ошибка ответа, а не повод перезаписать сцену.
    Остальные поля при сборке берутся из входа, поэтому здесь их не сверяем.
    """
    if not isinstance(cards, list):
        return ["поле «кадры» — не список"]
    if len(cards) != len(kadry_in):
        return [f"кадров {len(cards)} вместо {len(kadry_in)}"]
    problems: list[str] = []
    for expected, got in zip(kadry_in, cards, strict=False):
        if not isinstance(got, dict):
            problems.append(f"кадр {expected.get('id')}: карточка не объект")
            continue
        shot_id = str(expected.get("id") or "")
        if str(got.get("id") or "") != shot_id:
            problems.append(f"кадр {shot_id}: id изменился на {got.get('id')!r}")
        # Порядок модель не обязана возвращать: в ответе его может не быть вовсе
        # (промт просит править только отдельные поля), а порядок кадра уже
        # закреплён его id. Сверяем только присланный порядок.
        got_order = str(got.get("порядок") or "").strip()
        expected_order = str(expected.get("порядок") or "").strip()
        if got_order and expected_order and got_order != expected_order:
            problems.append(f"кадр {shot_id}: порядок изменился")
        if not str(got.get("промт_картинки") or "").strip():
            problems.append(f"кадр {shot_id}: пустой промт_картинки")
    return problems


def _fix_cards_merge(kadry_in: Sequence[Any], cards: Sequence[Any]) -> list[dict[str, Any]]:
    """Карточки для apply-ops: меняется ровно одно поле — ``промт_картинки``."""
    merged: list[dict[str, Any]] = []
    for original, got in zip(kadry_in, cards, strict=False):
        card = dict(original) if isinstance(original, dict) else {}
        card["промт_картинки"] = str(got.get("промт_картинки") or "").strip()
        merged.append(card)
    return merged



#: Поля кадра, которые правит «Проверка» (позиционирование и геометрия).
_CHECK_FIELDS: tuple[str, ...] = ("кто", "где", "позы", "фон", "промт_картинки")


def _check_cards_problems(kadry_in: Sequence[Any], cards: Any) -> list[str]:
    """Что не так с карточками из ответа «Проверки».

    Нода меняет только положение/состав персонажей. Всё, что меняет
    раскадровку (число кадров, порядок, id), — ошибка ответа, а не повод
    перезаписать сцену.
    """
    if not isinstance(cards, list):
        return ["поле «кадры» — не список"]
    if len(cards) != len(kadry_in):
        return [f"кадров {len(cards)} вместо {len(kadry_in)}"]
    problems: list[str] = []
    for expected, got in zip(kadry_in, cards, strict=False):
        if not isinstance(got, dict):
            problems.append(f"кадр {expected.get('id')}: карточка не объект")
            continue
        shot_id = str(expected.get("id") or "")
        if str(got.get("id") or "") != shot_id:
            problems.append(f"кадр {shot_id}: id изменился на {got.get('id')!r}")
        # Порядок модель не обязана возвращать: в ответе его может не быть вовсе
        # (промт просит править только отдельные поля), а порядок кадра уже
        # закреплён его id. Сверяем только присланный порядок.
        got_order = str(got.get("порядок") or "").strip()
        expected_order = str(expected.get("порядок") or "").strip()
        if got_order and expected_order and got_order != expected_order:
            problems.append(f"кадр {shot_id}: порядок изменился")
    return problems


def _check_cards_merge(
    kadry_in: Sequence[Any], cards: Sequence[Any]
) -> list[dict[str, Any]]:
    """Карточки для записи: меняются только поля ``_CHECK_FIELDS``.

    Всё остальное (план, ракурс, высота, действие, промты старта/конца,
    фон_код, id, порядок) берётся из входа — модель их не переписывает.
    Пустой ``кто``/``где``/``позы`` — легальная правка (персонажа выписали),
    пустой ``промт_картинки`` — нет: промт не обнуляем.
    """
    merged: list[dict[str, Any]] = []
    for original, got in zip(kadry_in, cards, strict=False):
        card = dict(original) if isinstance(original, dict) else {}
        source = got if isinstance(got, dict) else {}
        for key in _CHECK_FIELDS:
            if key not in source:
                continue
            value = str(source.get(key) or "").strip()
            if key == "промт_картинки" and not value:
                continue
            card[key] = value
        merged.append(card)
    return merged




async def _run_check(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Шаг: проверка и корректировка кадров — позиционирование и геометрия.

    Стоит после «Фонов»: кадры и карточка фона уже есть. Правит только состав
    персонажей кадра (``кто``), их место (``где``), положение и действие
    (``позы``), описание видимого фона (``фон``) и положение в ``промт_картинки``.
    Непрерывность проверяется по предыдущему кадру массива, экранные стороны —
    из ракурса кадра относительно точки обзора фона. Число, порядок, план и
    остальные поля кадров защищены валидацией и не уезжают.
    """
    apply = _apply()
    scenes = await apply.load_scenes(session, project)
    if not scenes:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет сцен — сначала «Сцены по плану»"
        )
    characters = await apply.load_characters(session, project)
    backgrounds = await apply.load_backgrounds(session, project)
    master = _read_master(project, node_key, _BY_KIND["check"])
    vo_source = _vo().shots_node_vo_source(project, _BY_KIND["shots"].node_id)
    jobs: list[dict[str, Any]] = []
    for index, frame in enumerate(scenes):
        scene = _scene_dict(frame)
        kadry = _frames_of(frame)
        if not kadry:
            continue
        mechanical = _shot_mechanics(
            kadry, vo_mode=vo_source is not None, scene=scene
        )
        neighbour_prev = _scene_dict(scenes[index - 1]) if index > 0 else None
        neighbour_next = (
            _scene_dict(scenes[index + 1]) if index + 1 < len(scenes) else None
        )
        prompt = _render(
            master,
            сцена=_json(scene),
            кадры=_json(kadry),
            реестр_персонажи=_json(_registry_list(characters)),
            реестр_фоны=_json([backgrounds[code] for code in sorted(backgrounds)]),
            механические_нарушения=_json(mechanical),
            соседи=_json({"предыдущая": neighbour_prev, "следующая": neighbour_next}),
        )
        jobs.append({"scene": scene, "frame": frame, "kadry": kadry, "prompt": prompt})
    if not jobs:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет кадров — сначала «Шоты»"
        )

    reports: list[dict[str, Any]] = []

    async def _ask_scene(job: dict[str, Any]) -> dict[str, Any]:
        """Спросить правки одной сцены, переспрашивая при битом наборе кадров.

        Модель иногда возвращает меньше кадров, чем было во входе («кадров 0
        вместо 6») — раньше это валило всю ноду и она перезапускалась с первой
        сцены, теряя уже сделанное. Теперь такая сцена переспрашивается до трёх
        раз, остальные сцены пачки продолжают работу.
        """
        prompt = str(job["prompt"])
        problems: list[str] = []
        for attempt in range(1, 4):
            try:
                payload = await _ask_json(
                    project, node_key, prompt, "Исправленные кадры этой сцены."
                )
            except Exception as exc:  # noqa: BLE001 — обрыв/битый JSON у шлюза
                problems = [f"ответ модели не разобран: {exc}"]
                logger.warning(
                    "[#%s] %s: сцена %s — ответ не разобран (попытка %s/3): %s",
                    getattr(project, "id", "?"),
                    node_key,
                    job["scene"]["номер"],
                    attempt,
                    str(exc)[:200],
                )
                if attempt == 3:
                    raise
                continue
            cards = payload.get("кадры") if isinstance(payload, dict) else None
            problems = _check_cards_problems(job["kadry"], cards)
            if not problems:
                return {**job, "payload": payload}
            logger.warning(
                "[#%s] %s: сцена %s — набор кадров не принят (попытка %s/3): %s",
                getattr(project, "id", "?"),
                node_key,
                job["scene"]["номер"],
                attempt,
                "; ".join(problems[:3]),
            )
            prompt = (
                str(job["prompt"])
                + "\n\nПРЕДЫДУЩИЙ ОТВЕТ НЕ ПРИНЯТ: "
                + "; ".join(problems[:3])
                + ".\nВерни ВСЕ кадры сцены ровно в том же количестве и с теми же id,"
                " что во входе: правь только кто/где/позы/фон/промт_картинки, ничего не выбрасывай."
            )
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: сцена {job['scene']['номер']} — "
            + "; ".join(problems[:3])
        )

    async def _commit(answer: dict[str, Any]) -> None:
        scene, kadry_in = answer["scene"], answer["kadry"]
        payload = answer["payload"]
        cards = payload.get("кадры")
        problems = _check_cards_problems(kadry_in, cards)
        if problems:
            raise RuntimeError(
                f"#{getattr(project, 'id', '?')} {node_key}: сцена {scene['номер']} — "
                + "; ".join(problems[:3])
            )
        fixed = _check_cards_merge(kadry_in, cards)
        changed = sum(
            1
            for before, after in zip(kadry_in, fixed, strict=False)
            if any(
                str(before.get(key) or "").strip()
                != str(after.get(key) or "").strip()
                for key in _CHECK_FIELDS
            )
        )
        if changed:
            # Кадры сцены живут в ``Frame.attrs["кадры"]``: точечный патч
            # атрибутов сцены, а не apply-ops по ядру — ``db_apply`` не знает
            # поле «кадры» и валится «неизвестные поля ['кадры']» (поймано
            # живым прогоном 2026-11-21 01:33).
            await apply.write_scene_attrs(session, project, scene["id"], {"кадры": fixed})
            await session.commit()
        report = payload.get("report") if isinstance(payload.get("report"), dict) else {}
        verdict = str(report.get("verdict") or ("fixed" if changed else "pass"))
        if verdict not in ("pass", "fixed", "warn"):
            verdict = "fixed" if changed else "pass"
        reports.append(
            {
                "номер": scene["номер"],
                "verdict": verdict,
                "changed": changed,
                "violations": [
                    row for row in report.get("violations") or [] if isinstance(row, dict)
                ],
                "unresolved": [str(item) for item in report.get("unresolved") or []],
            }
        )

    size, stagger = _parallel_limits()
    logger.info(
        "[#%s] %s: сцен с кадрами %s, пачка %s, пауза %.1f с",
        getattr(project, "id", "?"),
        node_key,
        len(jobs),
        size,
        stagger,
    )
    await _run_in_batches(
        jobs,
        _ask_scene,
        _commit,
        size=size,
        stagger=stagger,
        project_id=getattr(project, "id", "?"),
        node_key=node_key,
        label=lambda job: job["scene"]["номер"],
        rolling=True,
    )
    fixed_total = sum(int(row["changed"]) for row in reports)
    violations_total = sum(len(row["violations"]) for row in reports)
    unresolved_total = sum(len(row["unresolved"]) for row in reports)
    path = apply.save_artifact(
        project,
        node_key,
        ARTIFACT_CHECK,
        {"сцены": reports, "правлено": fixed_total},
    )
    return NodeResult(
        reply_text=(
            f"проверка кадров: сцен {len(reports)}, правлено кадров {fixed_total}, "
            f"нарушений {violations_total}, unresolved {unresolved_total}"
        ),
        output_paths=[Path(path)],
    )



async def _run_fix(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Шаг: правка ``промт_картинки`` кадров сцены — последняя нода цепочки.

    Стоит после «Отчёта»: правки промтов идут в самом конце, перед генерацией
    картинок. В отличие от «QC» нода не только находит нарушения, но и
    **дописывает промты**: мизансцена и кто перед кем, инварианты единого
    исходного фона сцены, камера и взгляд, запрет повторять исходный кадр
    фона, логика последовательности, планировка и движение. Кадры правятся
    строго последовательно, 1 → N. Правит только ``промт_картинки``: число,
    порядок, план и остальные поля кадров защищены валидацией и не уезжают.
    """
    apply = _apply()
    scenes = await apply.load_scenes(session, project)
    if not scenes:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет сцен — сначала «Сцены по плану»"
        )
    characters = await apply.load_characters(session, project)
    backgrounds = await apply.load_backgrounds(session, project)
    master = _read_master(project, node_key, _BY_KIND["fix"])
    vo_source = _vo().shots_node_vo_source(project, _BY_KIND["shots"].node_id)
    jobs: list[dict[str, Any]] = []
    for index, frame in enumerate(scenes):
        scene = _scene_dict(frame)
        kadry = _frames_of(frame)
        if not kadry:
            continue
        mechanical = _shot_mechanics(
            kadry, vo_mode=vo_source is not None, scene=scene
        )
        neighbour_prev = _scene_dict(scenes[index - 1]) if index > 0 else None
        neighbour_next = (
            _scene_dict(scenes[index + 1]) if index + 1 < len(scenes) else None
        )
        prompt = _render(
            master,
            сцена=_json(scene),
            кадры=_json(kadry),
            реестр_персонажи=_json(_registry_list(characters)),
            реестр_фоны=_json([backgrounds[code] for code in sorted(backgrounds)]),
            механические_нарушения=_json(mechanical),
            соседи=_json({"предыдущая": neighbour_prev, "следующая": neighbour_next}),
        )
        jobs.append({"scene": scene, "frame": frame, "kadry": kadry, "prompt": prompt})
    if not jobs:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет кадров — сначала «Шоты»"
        )

    reports: list[dict[str, Any]] = []

    async def _ask_scene(job: dict[str, Any]) -> dict[str, Any]:
        """Спросить правки одной сцены, переспрашивая при битом наборе кадров.

        Модель иногда возвращает меньше кадров, чем было во входе («кадров 0
        вместо 6») — раньше это валило всю ноду и она перезапускалась с первой
        сцены, теряя уже сделанное. Теперь такая сцена переспрашивается до трёх
        раз, остальные сцены пачки продолжают работу.
        """
        prompt = str(job["prompt"])
        problems: list[str] = []
        for attempt in range(1, 4):
            try:
                payload = await _ask_json(
                    project, node_key, prompt, "Исправленные кадры этой сцены."
                )
            except Exception as exc:  # noqa: BLE001 — обрыв/битый JSON у шлюза
                problems = [f"ответ модели не разобран: {exc}"]
                logger.warning(
                    "[#%s] %s: сцена %s — ответ не разобран (попытка %s/3): %s",
                    getattr(project, "id", "?"),
                    node_key,
                    job["scene"]["номер"],
                    attempt,
                    str(exc)[:200],
                )
                if attempt == 3:
                    raise
                continue
            cards = payload.get("кадры") if isinstance(payload, dict) else None
            problems = _fix_cards_problems(job["kadry"], cards)
            if not problems:
                return {**job, "payload": payload}
            logger.warning(
                "[#%s] %s: сцена %s — набор кадров не принят (попытка %s/3): %s",
                getattr(project, "id", "?"),
                node_key,
                job["scene"]["номер"],
                attempt,
                "; ".join(problems[:3]),
            )
            prompt = (
                str(job["prompt"])
                + "\n\nПРЕДЫДУЩИЙ ОТВЕТ НЕ ПРИНЯТ: "
                + "; ".join(problems[:3])
                + ".\nВерни ВСЕ кадры сцены ровно в том же количестве и с теми же id,"
                " что во входе: правь только промт_картинки, ничего не выбрасывай."
            )
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: сцена {job['scene']['номер']} — "
            + "; ".join(problems[:3])
        )

    async def _commit(answer: dict[str, Any]) -> None:
        scene, kadry_in = answer["scene"], answer["kadry"]
        payload = answer["payload"]
        cards = payload.get("кадры")
        problems = _fix_cards_problems(kadry_in, cards)
        if problems:
            raise RuntimeError(
                f"#{getattr(project, 'id', '?')} {node_key}: сцена {scene['номер']} — "
                + "; ".join(problems[:3])
            )
        fixed = _fix_cards_merge(kadry_in, cards)
        changed = sum(
            1
            for before, after in zip(kadry_in, fixed, strict=False)
            if str(before.get("промт_картинки") or "").strip()
            != str(after.get("промт_картинки") or "").strip()
        )
        if changed:
            # Кадры сцены живут в ``Frame.attrs["кадры"]``: точечный патч
            # атрибутов сцены, а не apply-ops по ядру — ``db_apply`` не знает
            # поле «кадры» и валится «неизвестные поля ['кадры']» (поймано
            # живым прогоном 2026-11-21 01:33).
            await apply.write_scene_attrs(session, project, scene["id"], {"кадры": fixed})
            await session.commit()
        report = payload.get("report") if isinstance(payload.get("report"), dict) else {}
        verdict = str(report.get("verdict") or ("fixed" if changed else "pass"))
        if verdict not in ("pass", "fixed", "warn"):
            verdict = "fixed" if changed else "pass"
        reports.append(
            {
                "номер": scene["номер"],
                "verdict": verdict,
                "changed": changed,
                "violations": [
                    row for row in report.get("violations") or [] if isinstance(row, dict)
                ],
                "unresolved": [str(item) for item in report.get("unresolved") or []],
            }
        )

    size, stagger = _parallel_limits()
    logger.info(
        "[#%s] %s: сцен с кадрами %s, пачка %s, пауза %.1f с",
        getattr(project, "id", "?"),
        node_key,
        len(jobs),
        size,
        stagger,
    )
    await _run_in_batches(
        jobs,
        _ask_scene,
        _commit,
        size=size,
        stagger=stagger,
        project_id=getattr(project, "id", "?"),
        node_key=node_key,
        label=lambda job: job["scene"]["номер"],
        rolling=True,
    )
    fixed_total = sum(int(row["changed"]) for row in reports)
    violations_total = sum(len(row["violations"]) for row in reports)
    unresolved_total = sum(len(row["unresolved"]) for row in reports)
    path = apply.save_artifact(
        project,
        node_key,
        ARTIFACT_FIX,
        {"сцены": reports, "правлено": fixed_total},
    )
    return NodeResult(
        reply_text=(
            f"правки кадров: сцен {len(reports)}, правлено промтов {fixed_total}, "
            f"нарушений {violations_total}, unresolved {unresolved_total}"
        ),
        output_paths=[Path(path)],
    )


#: Механические коды кадров, которые в режиме VO снимаются: старый потолок
#: «не больше 6 кадров на сцену» противоречит правилу владельца «весь закадр
#: разложен по кадрам»: на 600–900 знаков сцены нужно 7–10 кадров.
VO_RELAXED_SHOT_CODES: tuple[str, ...] = ("R-SHOT-CEILING",)


def _reply_pair_shot_ids(kadry: Sequence[Any]) -> set[str]:
    """Кадры встречных реплик: пара разных говорящих подряд.

    По канону промта у такой пары один план и один ракурс, поэтому повтор сетапа
    здесь разрешён, а механическое ``R-PLAN-SAME`` — ложное замечание.
    """
    from app.services.plan_cinema.shot_dialogue import dialogue_rows

    shots = [item for item in kadry if isinstance(item, dict)]
    ids: set[str] = set()
    for previous, current in zip(shots, shots[1:], strict=False):
        try:
            previous_rows, current_rows = dialogue_rows(previous), dialogue_rows(current)
        except ValueError:
            continue
        if not previous_rows or not current_rows:
            continue
        before, after = previous_rows[-1], current_rows[0]
        if not all(isinstance(row.get(key), str) and row[key].strip()
                   for row in (before, after) for key in ("кто", "текст")):
            continue
        if before["кто"] == after["кто"]:
            continue
        for shot in (previous, current):
            shot_id = str(shot.get("id") or "").strip()
            if shot_id:
                ids.add(shot_id)
    return ids


def _shot_mechanics(
    kadry: Sequence[Any],
    *,
    vo_mode: bool = False,
    scene: Mapping[str, Any] | None = None,
) -> list[str]:
    """Механические нарушения кадров; в режиме VO потолок кадров снят.

    Только валидатор ``shot_rules_v2``. Проверки непрерывности (30°, стороны,
    телепорты персонажей) удалены решением владельца 2026-11-21: кадры не
    разводятся кодом, QC ничего про угол не пишет. Ложное ``R-PLAN-SAME``
    у встречных реплик снимается: одинаковый сетап у пары диалога — канон.
    """
    problems = list(_gates().shots_gate_problems(kadry, vo_mode=False))
    if vo_mode:
        problems = [
            item
            for item in problems
            if not any(item.startswith(code) for code in VO_RELAXED_SHOT_CODES)
        ]
    reply_pair_ids = _reply_pair_shot_ids(kadry)
    if reply_pair_ids:
        problems = [
            item
            for item in problems
            if not (
                item.startswith("R-PLAN-SAME ")
                and any(f" {shot_id}:" in item for shot_id in reply_pair_ids)
            )
        ]
    return problems


def _vo_chunks_by_number(
    project: Any, shots_key: str, scenes: Sequence[Any]
) -> dict[int, str]:
    """Куски закадра по сценам для ремонтного прохода.

    Источник правды — ``Frame.voiceover_text`` сцены (его пишет сама нода
    «Шоты» в режиме VO); если он пуст (старый прогон) — берём ``закадр_план``
    из артефакта ``shots.json``.
    """
    chunks: dict[int, str] = {}
    for frame in scenes:
        number = int(_scene_dict(frame)["номер"])
        text = str(getattr(frame, "voiceover_text", "") or "").strip()
        if text:
            chunks[number] = text
    if chunks:
        return chunks
    data = _apply().read_artifact(project, shots_key, ARTIFACT_SHOTS)
    if isinstance(data, dict):
        for row in data.get("закадр_план") or []:
            if not isinstance(row, dict):
                continue
            try:
                chunks[int(row.get("номер") or 0)] = str(row.get("закадр") or "").strip()
            except (TypeError, ValueError):
                continue
    return chunks


async def _shots_repair_pass(
    session: Any,
    project: Any,
    *,
    qc_node_key: str,
    scenes: list[dict[str, Any]],
    violations: list[dict[str, Any]],
) -> list[int]:
    """Переспросить кадры сцен, где QC нашёл нарушения.

    Модель ноды шотов получает ту же сцену, фон и разбор QC с указанием кадра:
    правится лестница кадров, затем она снова идёт через код-валидатор. Возвращает
    номера сцен, которые реально переписались (их проверяет повторный QC).
    """
    apply = _apply()
    gates = _gates()
    vo = _vo()
    shots_key = _BY_KIND["shots"].node_id
    all_scenes = await apply.load_scenes(session, project)
    frames_by_number = {int(_scene_dict(frame)["номер"]): frame for frame in all_scenes}
    backgrounds = await apply.load_backgrounds(session, project)
    # Реестр персонажей — как и в основном прогоне шотов: ремонт после QC
    # не должен терять имена и внешность героев.
    registry = _registry_list(await apply.load_characters(session, project))
    # Ремонт после QC обязан сохранить режим VO: иначе с отремонтированной
    # сцены исчезнут закадры, а полный текст перестанет сходиться.
    vo_source = vo.shots_node_vo_source(project, shots_key)
    vo_chunks = (
        _vo_chunks_by_number(project, shots_key, all_scenes)
        if vo_source is not None
        else {}
    )
    repaired: list[int] = []
    for row in scenes:
        number = int(row["номер"])
        frame = frames_by_number.get(number)
        if frame is None:
            continue
        scene = _scene_dict(frame)
        speech = _speech_of(frame)
        background = backgrounds.get(scene["фон"])
        if background is None:
            continue
        scene_vo = str(vo_chunks.get(number) or "")
        if vo_source is not None and not scene_vo:
            logger.warning(
                "[#%s] %s: сцена %s — режим VO, но куска закадра нет "
                "(voiceover_text пуст и в shots.json его нет), правлю по старой ветке",
                getattr(project, "id", "?"),
                qc_node_key,
                number,
            )
        scene_notes = [
            item for item in violations if int(item.get("сцена") or 0) == number
        ]
        if scene_vo:
            base_prompt = _render_vo(
                _read_vo_prompt(project, VO_SHOTS_PROMPT, shots_key),
                UUID_СЦЕНЫ=scene["id"],
                СЦЕНА=_json(scene),
                РЕЧЬ=_json(speech),
                ФОН=_json(background),
                ЗАКАДР_СЦЕНЫ=scene_vo,
                РЕЕСТР=_json(registry),
            )
        else:
            base_prompt = _render(
                _read_master(project, shots_key, _BY_KIND["shots"]),
                UUID_СЦЕНЫ=scene["id"],
                СЦЕНА=_json(scene),
                РЕЧЬ=_json(speech),
                ФОН=_json(background),
            )
        notes = "\n".join(
            f"- {item.get('shot') or 'сцена'}: {item.get('code') or '?'} — {item.get('detail') or ''}"
            for item in scene_notes[:10]
        )
        prompt = (
            base_prompt
            + "\n\n## Исправь после QC\n\n"
            "QC кадров этой сцены нашёл несоответствия. Пересобери кадры сцены "
            "целиком и убери ровно эти:\n"
            + notes
            + "\nКадр, на который указал QC, больше не должен объяснять движение "
            "против его же промта; соседние сцены и фон не меняй."
        )
        if scene_vo:
            prompt += (
                "\nЗакадровый текст сцены при правке обязан остаться разложенным "
                "по кадрам слово в слово: склейка «закадр» всех кадров = кусок сцены."
            )
        payload = await _ask_json(project, shots_key, prompt, "Шоты этой сцены целиком.")
        ops = payload.get("ops")
        if not isinstance(ops, list) or not ops:
            continue
        kadry: list[Any] = []
        for op in ops:
            if not isinstance(op, dict):
                continue
            fields = op.get("fields")
            if isinstance(fields, dict) and isinstance(fields.get("кадры"), list):
                kadry.extend(_normalize_kadry(fields["кадры"], speech, scene, background))
        if scene_vo:
            kadry = _kadry_in_order([item for item in kadry if isinstance(item, dict)])
            lost = vo.shots_partition_problems(scene_vo, kadry)
            if lost:
                logger.warning(
                    "[#%s] %s: сцена %s после правки QC — закадр разложен кодом (%s)",
                    getattr(project, "id", "?"),
                    qc_node_key,
                    number,
                    json.dumps(lost[:3], ensure_ascii=False),
                )
                kadry = vo.distribute_scene_vo(scene_vo, kadry)
            kadry = vo.with_durations(kadry)
        problems = list(gates.shots_dialogue_problems_plan(kadry, speech))
        problems.extend(_shot_mechanics(kadry, vo_mode=bool(scene_vo), scene=scene))
        if not scene_vo:
            from app.services.plan_cinema.shot_filming import filming_problems

            problems.extend(filming_problems(kadry, registry))
        if problems:
            logger.warning(
                "[#%s] %s: сцена %s после правки не прошла валидатор — %s",
                getattr(project, "id", "?"),
                qc_node_key,
                number,
                json.dumps(problems[:3], ensure_ascii=False),
            )
            continue
        kadry = [
            {**item, "номер": position} if isinstance(item, dict) else item
            for position, item in enumerate(kadry, 1)
        ]
        await apply.write_scene_attrs(
            session, project, scene["id"], {"кадры": kadry}
        )
        if scene_vo:
            frame.voiceover_text = scene_vo
            frame.duration_seconds = round(
                sum(
                    float(item.get("длительность") or 0)
                    for item in kadry
                    if isinstance(item, dict)
                ),
                2,
            )
        # Коммит после каждой отремонтированной сцены: иначе нода держит
        # write-lock SQLite на все вызовы модели ремонтного прохода, и леджер
        # не может записать llm_calls (тот же BUG-006, что в dialogues/shots).
        await session.commit()
        repaired.append(number)
    if repaired:
        await session.flush()
    return repaired


#: Коды про стык соседних сцен: это замечание раскадровке, не провал сцены.
_CROSS_SCENE_CODES = frozenset({"R-SEM-CONTINUITY"})

#: Счётчики последней сцены (их же возвращает ``_apply_style_to_kadry``).
_STYLE_COUNTS: dict[str, dict[str, int]] = {}

#: Предел тела промта кадра по валидатору: ``shot_rules_v2.PROMPT_BODY_MAX``.
_CADR_BODY_MAX = 4000
#: STYLE-блок кадра: предел 700 символов (R-STYLE-LEN), запас сцены — 200.
#: В keys `frame_style.max_style_chars_v2` нет, поэтому считаем локально.
_STYLE_BLOCK_LIMIT_V2 = 700
_MIN_SCENE_BUDGET = 200


def _max_style_chars_v2(limit: int | None = None) -> int:
    """Предел STYLE-блока v2: 700 символов и не больше остатка бюджета."""
    from app.services import frame_style

    lim = frame_style.body_limit() if limit is None else int(limit)
    return min(_STYLE_BLOCK_LIMIT_V2, max(0, lim - _MIN_SCENE_BUDGET))


#: Сколько раз спрашивать модель по сцене, если ответ не разобрался как JSON.
_SHOTS_ATTEMPTS = 3


def _compact_style(style_text: str, limit: int) -> str:
    """Сжать файл стиля до бюджета STYLE-блока (≤ ``limit``).

    В файле стиля много пояснений для человека; картинке хватает первых
    абзацев: режем по границе предложения, чтобы блок остался читаемым и
    проходил ``R-STYLE-LEN``. Если файл уже короткий — не трогаем.
    """
    text = " ".join(str(style_text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for separator in (". ", "! ", "? ", "; "):
        position = cut.rfind(separator)
        if position > limit // 2:
            return cut[: position + 1]
    return cut.rstrip()


def _apply_style_to_kadry(
    frame_style: Any,
    frame: Any,
    style_text: str,
    style_name: str,
    limit: int | None = None,
) -> dict[str, int]:
    """Дописать STYLE-блок в кадры одной сцены-``Frame`` и сохранить в ``attrs``.

    Мастер K1 идёт штатным ``apply_style_to_frames``: он берёт сцену из
    ``промт_картинки``, кладёт исходник в ``промт_без_стиля``, пишет ``промт`` и
    ``image_prompt`` по переданному бюджету — режется сцена по предложению,
    стиль никогда.

    Остальные кадры сцены в план-группе не отдельные ``Frame``, а строки
    ``attrs["кадры"]``, поэтому штатный ``apply_style_to_child_prompts`` их не
    видит. Дописываем их сами тем же публичным ``compose_styled_prompt`` и с тем
    же бюджетом; исходник — в ``промт_без_стиля``, повтор идемпотентен.

    ``limit`` = тело промта (4000 по валидатору) + длина сжатого STYLE-блока,
    чтобы итог не вылетал за ``R-PROMPT-LEN``.
    """
    from sqlalchemy.orm.attributes import flag_modified

    report = frame_style.apply_style_to_frames(
        [frame],
        style_name=style_name,
        style_text=style_text,
        limit=limit,
        set_ready_status=False,
    )
    raw = report.get("counts") or {}
    kadry = _frames_of(frame)
    limit = frame_style.body_limit() if limit is None else int(limit)
    style_clean = str(style_text or "").strip()
    master = frame_style.master_index(kadry)
    trimmed_children = 0
    for index, entry in enumerate(kadry):
        # Мастеру промт уже дописал apply_style_to_frames; остальным — сами.
        if index == master:
            continue
        base = str(entry.get(frame_style.SCENE_RAW_KEY) or "").strip() or str(
            frame_style.strip_style(entry.get(frame_style.MAIN_PROMPT_KEY)) or ""
        ).strip()
        if not base:
            continue
        final, _scene_cut, trimmed = frame_style.compose_styled_prompt(
            base, style_clean, limit=limit
        )
        if not final or final == str(entry.get(frame_style.MAIN_PROMPT_KEY) or ""):
            continue
        entry[frame_style.MAIN_PROMPT_KEY] = final
        entry[frame_style.SCENE_RAW_KEY] = base
        if trimmed:
            trimmed_children += 1
        entry[frame_style.STYLE_NAME_KEY] = frame_style.clean_style_name(style_name)
    # «Дети» считаются по факту наличия STYLE-блока в их промтах, а не по
    # числу записей в этом проходе: повторный прогон ничего не меняет, но
    # кадры уже стилизованы, и отчёт не должен показывать 0.
    children = sum(
        1
        for idx, ent in enumerate(kadry)
        if idx != master and str(ent.get(frame_style.STYLE_NAME_KEY) or "").strip()
    )
    attrs = dict(frame.attrs or {})
    attrs["кадры"] = kadry
    frame.attrs = attrs
    flag_modified(frame, "attrs")
    counts = {
        "shots": len(kadry),
        "master": int(raw.get("image_prompt_written", 0) or 0),
        "children": children,
        "trimmed": int(raw.get("trimmed", 0) or 0) + trimmed_children,
        "no_prompt": int(raw.get("no_prompt", 0) or 0),
    }
    _STYLE_COUNTS["last"] = counts
    return counts


def _style_text_from_slot(node_key: str, name: str, text: Any) -> str:
    """Текст стиля из загруженного «своего промта».

    Поле выбора стиля хранит имя файла, но текст лежит в библиотеке промтов как
    ``<имя>.md`` (файл стиля в папке стилей при этом не создаётся). Если текст
    слота не похож на стиль — это мастер-промт шага, и брать его нельзя.
    """
    from app.services import frame_style
    from app.services.excel_gpt_node import EXCEL_GPT_STEP_CODE
    from app.services.prompt_library import prompt_path

    candidates: list[tuple[str, bool]] = [(str(text or "").strip(), False)]
    try:
        path = prompt_path(EXCEL_GPT_STEP_CODE, name)
        if path.is_file():
            candidates.append(
                (path.read_text(encoding="utf-8", errors="replace").strip(), True)
            )
    except Exception:  # noqa: BLE001 — путь промта не критичен, важен текст слота
        logger.debug("[%s] не удалось прочитать промт %r", node_key, name)
    for item, from_named_file in candidates:
        if _looks_like_style(item, named_file=from_named_file):
            return frame_style.normalize_style_text(item)
    logger.warning(
        "[%s] стиль %r не найден как файл, а текст слота не похож на стиль — "
        "беру стиль по умолчанию",
        node_key,
        name,
    )
    return ""


def _looks_like_style(text: str, *, named_file: bool = False) -> bool:
    """Стиль — короткий визуальный блок, не мастер-промт шага.

    ``named_file`` — текст взят из промта шага по имени привязки (``warhamer``,
    ``style_*``): такие файлы бывают длиннее 1500 символов (warhamer.md — 2885),
    и раньше они отбрасывались как «не стиль», из-за чего нода молча уходила в
    стиль по умолчанию (акварель-нуар) при живом выборе Warhammer. Мастер-промты
    шагов всё равно отсекаются по «## » и по «Ты …» в начале.
    """
    clean = (text or "").strip()
    limit = 6000 if named_file else 1500
    if len(clean) < 40 or len(clean) > limit:
        return False
    # Мастер-промты шагов начинаются с постановки роли и содержат разделы «##».
    return "## " not in clean and "Ты " not in clean[:200]


def _resolve_style(project: Any, node_key: str) -> tuple[str, str]:
    """(имя стиля, текст стиля) для ноды: файл стилей или загруженный текст."""
    from app.services import frame_style
    from app.services.excel_gpt_node import EXCEL_GPT_STEP_CODE
    from app.services.prompt_library import read_resolved_project_prompt

    try:
        variant, _path, _text, prompt_source = read_resolved_project_prompt(
            project, EXCEL_GPT_STEP_CODE, node_key=node_key, slot_id="main"
        )
    except FileNotFoundError:
        variant, _text, prompt_source = "", "", "missing"
    style_name = ""
    style_text = ""
    # Стиль выбирают двумя способами: файлом из папки стилей (имя файла) или
    # загрузкой текста в «свой промт» — тогда в поле стоит имя загруженного
    # файла, а файла стиля с таким именем нет. Второй способ законный: текст
    # приходит содержимым слота, и брать его надо оттуда, а не искать файл.
    candidate = frame_style.clean_style_name(variant)
    is_default_variant = candidate in ("", "default", "по умолчанию")
    if not is_default_variant:
        path = frame_style.style_path(candidate)
        if path is None:
            path = next(
                (
                    item
                    for item in sorted(frame_style.styles_dir().glob("*.md"))
                    if item.stem == candidate and item.is_file()
                ),
                None,
            )
        if path is not None:
            style_name = path.stem
            style_text = frame_style.normalize_style_text(
                path.read_text(encoding="utf-8", errors="replace")
            )
        else:
            style_name = candidate
            style_text = _style_text_from_slot(node_key, candidate, _text)
    if not style_text:
        style_name = frame_style.DEFAULT_STYLE
        style_text = frame_style.load_style_text(style_name)
    logger.info(
        "[%s] стиль: %s (источник %s), символов %s",
        node_key,
        style_name,
        prompt_source,
        len(style_text),
    )
    return style_name, style_text


async def _run_style(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Шаг 8: стиль (код, без GPT): STYLE-блок в поля кадров сцен ``attrs["кадры"]``.

    Промтов на уровне сцены в группе нет: промты живут в кадрах
    (``промт_картинки``), поэтому стиль идёт по кадрам каждой сцены: мастеру
    K1 — штатным ``apply_style_to_frames``, остальным — тем же
    ``compose_styled_prompt`` (см. ``_apply_style_to_kadry``). Реплики не
    трогаются: стиль касается промтов, а не текста.
    """
    apply = _apply()

    from app.services import frame_style

    style_name, style_text = _resolve_style(project, node_key)
    # Промт кадра живёт в бюджете валидатора кадров: тело ≤ 4000 символов,
    # STYLE-блок ≤ 700 (R-STYLE-LEN). Полный файл стиля (≈3500) не влезает,
    # поэтому берём сжатый блок и считаем от него бюджет сцены.
    style_text = _compact_style(
        style_text, _max_style_chars_v2()
    )
    body_limit = _CADR_BODY_MAX + len(style_text)
    scenes = await apply.load_scenes(session, project)
    if not scenes:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет сцен — нечего стилить"
        )
    totals: dict[str, int] = {}
    per_scene: list[dict[str, Any]] = []
    for frame in scenes:
        kadry = _frames_of(frame)
        if not kadry:
            per_scene.append({"номер": int(frame.number or 0), "кадров": 0, "styled": 0})
            continue
        _apply_style_to_kadry(frame_style, frame, style_text, style_name, body_limit)
        counts = _STYLE_COUNTS["last"]
        for key, value in counts.items():
            if isinstance(value, int):
                totals[key] = totals.get(key, 0) + value
        per_scene.append(
            {
                "номер": int(frame.number or 0),
                "кадров": counts.get("shots", 0),
                "мастер": counts.get("master", 0),
                "дети": counts.get("children", 0),
                "обрезано": counts.get("trimmed", 0),
            }
        )
    await session.flush()
    # Стиль мог раздуть промты: после записи проверяем кадры тем же
    # механическим валидатором, что и нода шотов (R-PROMPT-LEN, R-STYLE-LEN).
    # В VO-режиме валидатор идёт с vo_mode=True, иначе снимался бы потолок
    # кадров по «без закадра» и сцена из 7+ кусков закадра валила шаг стиля.
    style_block_len = len(style_text)
    vo_mode = False
    try:
        shots_key = _BY_KIND["shots"].node_id
        vo_mode = _vo().shots_node_vo_source(project, shots_key) is not None
    except Exception:  # noqa: BLE001 — VO-источник не критичен для стиля
        logger.debug("[%s] не удалось определить VO-режим", node_key, exc_info=True)
    problems: list[str] = []
    for frame in scenes:
        items = _gates().shots_gate_problems(
            _frames_of(frame),
            vo_mode=vo_mode,
            style_block_len=style_block_len,
        )
        if vo_mode:
            items = [
                item
                for item in items
                if not any(item.startswith(code) for code in VO_RELAXED_SHOT_CODES)
            ]
        problems.extend(items)
    report = {
        "style": style_name,
        "style_chars": len(style_text),
        "style_file": str(frame_style.style_path(style_name) or ""),
        "counts": totals,
        "сцены": per_scene,
        "проблемы": problems[:12],
        "vo_mode": vo_mode,
        "project_id": getattr(project, "id", None),
        "node_key": node_key,
    }
    path = apply.save_artifact(project, node_key, ARTIFACT_STYLE, report)
    # Гейт после стиля больше не валит ноду: замечания механического
    # валидатора — дело ноды QC, а стиль обязан доводить шаг до конца.
    if not totals.get("master") and not totals.get("children"):
        logger.error(
            "[%s] стиль %s не лёг ни на один кадр — нет кадров или нет промтов (R-STYLE), смотри %s",
            node_key,
            style_name,
            path,
        )
    if problems:
        logger.warning(
            "[%s] после стиля кадры не проходят валидатор (не блокирую): %s",
            node_key,
            json.dumps(problems[:5], ensure_ascii=False),
        )
    return NodeResult(
        reply_text=(
            f"стиль {style_name}: кадров {totals.get('shots', 0)}, "
            f"мастеров {totals.get('master', 0)}, детей {totals.get('children', 0)}, "
            f"обрезано {totals.get('trimmed', 0)}, "
            f"замечаний валидатора {len(problems)}"
        ),
        output_paths=[path],
    )


async def _run_logic_audit(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Проверка логики: персонажи, предметы, локации, смешивание, аниме-сериал.

    Кодовая нода без LLM: читает scene_logic.json, cast.json, items.json,
    spatial-layout-v1.json и реестр Entity(character), сверяет их с правилами
    и пишет человеческий отчёт (JSON + MD + HTML) со списком проблем.
    """
    import re as _re
    from datetime import datetime, timedelta, timezone
    from html import escape as _esc

    from app.services import excel_characters
    from app.services.plan_cinema import locations_render
    from app.services.vision_check_db import load_character_rows

    apply = _apply()
    meta = project.meta if isinstance(project.meta, dict) else {}
    problems: list[dict[str, str]] = []
    checks: list[dict[str, Any]] = []
    counters: dict[str, Any] = {}

    def add(level: str, area: str, message: str, *, entity: str = "", where: str = "") -> None:
        problems.append(
            {
                "уровень": level,
                "область": area,
                "сущность": entity,
                "где": where,
                "сообщение": message,
            }
        )

    def _graph_key(suffix: str, default: str) -> str:
        cg = meta.get("canvas_graph") if isinstance(meta.get("canvas_graph"), dict) else {}
        for n in cg.get("nodes") or []:
            if str(n.get("id") or "").endswith(suffix):
                return str(n.get("id"))
        return default

    logic_key = _parse_logic_key(project, node_key)
    cast_key = _graph_key("pk_cast_lf", "n_excel_gpt_pk_cast_lf")
    items_key = _graph_key("pk_items_lf", "n_excel_gpt_pk_items_lf")
    loc_key = _graph_key("pk_locations_lf", "n_excel_gpt_pk_locations_lf")
    logic = apply.read_artifact(project, logic_key, "scene_logic.json") or {}
    scenes = logic.get("сцены") if isinstance(logic.get("сцены"), dict) else {}
    cast = apply.read_artifact(project, cast_key, "cast.json") or {}
    items_art = apply.read_artifact(project, items_key, "items.json") or {}
    cast_cards = cast.get("персонажи") if isinstance(cast.get("персонажи"), list) else []
    items_out = items_art.get("предметы") if isinstance(items_art.get("предметы"), list) else []
    items_skipped = items_art.get("пропущено") if isinstance(items_art.get("пропущено"), list) else []
    try:
        entity_rows = await load_character_rows(session, project)
    except Exception:  # noqa: BLE001
        entity_rows = []
    entity_by_id = {str(r.get("id") or ""): r for r in entity_rows}
    spatial_path = Path(project.data_dir) / "spatial-layout-v1.json"
    spatial: dict[str, Any] = {}
    if spatial_path.is_file():
        try:
            spatial = json.loads(spatial_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            spatial = {}
    spatial_plan = spatial.get("plan") if isinstance(spatial.get("plan"), dict) else spatial
    spatial_locs = spatial_plan.get("locations") if isinstance(spatial_plan.get("locations"), dict) else {}
    spatial_scenes = spatial_plan.get("scenes") if isinstance(spatial_plan.get("scenes"), dict) else {}

    declared_chars: dict[str, dict[str, Any]] = {}
    declared_items: dict[str, dict[str, Any]] = {}
    roots: list[str] = []
    scene_roots: dict[int, str] = {}
    units_all: list[tuple[int, dict[str, Any]]] = []
    for skey, scene in scenes.items():
        if not isinstance(scene, Mapping):
            continue
        no = int(scene.get("номер") or skey or 0)
        need = scene.get("нужно") if isinstance(scene.get("нужно"), Mapping) else {}
        for row in need.get("персонажи") or []:
            if not isinstance(row, Mapping):
                continue
            code = _first_text(row.get("код"))
            name = _first_text(row.get("имя"), row.get("name"))
            if not code or not name:
                continue
            if code not in declared_chars:
                declared_chars[code] = {
                    "код": code,
                    "имя": name,
                    "роль": _first_text(row.get("роль")),
                    "родитель": _first_text(
                        _first_text(row.get("родитель"), row.get("parent"), row.get("основа"))
                    ),
                    "что_изменилось": _first_text(
                        _first_text(row.get("что_изменилось"), row.get("изменение"), row.get("признак"))
                    ),
                    "сцены": [],
                }
            if no not in declared_chars[code]["сцены"]:
                declared_chars[code]["сцены"].append(no)
        for row in need.get("предметы") or []:
            if not isinstance(row, Mapping):
                continue
            code = _first_text(row.get("код"))
            name = _first_text(row.get("название"), row.get("name"), row.get("имя"))
            if not code or not name:
                continue
            if code not in declared_items:
                declared_items[code] = {"код": code, "название": name, "сцены": []}
            if no not in declared_items[code]["сцены"]:
                declared_items[code]["сцены"].append(no)
        root = _first_text(scene.get("код_локации"))
        scene_roots[no] = root
        if root and root not in roots:
            roots.append(root)
        for unit in scene.get("единицы") or []:
            if isinstance(unit, Mapping):
                units_all.append((no, unit))

    # ── Персонажи ──────────────────────────────────────────────────────────
    from app.services.plan_cinema.scene_intake import (
        _CLONE_RE as _CLONE_RE2,
        _LOC_CODE_RE,
        _NON_ITEM_RE,
        _collective_parts_in,
        _non_item_reason,
        location_code,
    )

    char_names = {row["имя"].casefold() for row in declared_chars.values()}
    seen_names: dict[str, str] = {}
    for code, row in declared_chars.items():
        name = row["имя"]
        role = row["роль"]
        if _CLONE_RE2.search(name) or _CLONE_RE2.search(role):
            add("ошибка", "персонажи", f"клон/копия записан персонажем: {name!r}", entity=code)
        parts = _collective_parts_in(name, char_names)
        if parts:
            add("ошибка", "персонажи", f"коллективный персонаж: {name!r} (части: {', '.join(parts)})", entity=code)
        if name.casefold() in seen_names:
            add("ошибка", "персонажи", f"дубль имени {name!r} у {seen_names[name.casefold()]} и {code}", entity=code)
        seen_names[name.casefold()] = code
        parent = row["родитель"]
        if parent:
            if parent == code or parent.casefold() == name.casefold():
                add("ошибка", "персонажи", f"родитель указывает на себя ({parent})", entity=code)
            elif parent not in declared_chars and parent.casefold() not in char_names:
                add("ошибка", "персонажи", f"родитель {parent!r} не заявлен в логике", entity=code)
            else:
                pcode = parent if parent in declared_chars else next(
                    (c for c, r in declared_chars.items() if r["имя"].casefold() == parent.casefold()), ""
                )
                if pcode:
                    if declared_chars[pcode]["родитель"]:
                        add("ошибка", "персонажи", f"родитель {parent!r} сам дочерний — основа должна быть базовой", entity=code)
                    row["_parent_code"] = pcode
            if not row["что_изменилось"]:
                add("ошибка", "персонажи", "у дочернего не заполнено «что_изменилось»", entity=code)
        elif row["что_изменилось"]:
            add("предупреждение", "персонажи", "«что_изменилось» заполнено, но родитель пуст", entity=code)

    cast_by_code = {
        _first_text(c.get("код")): c for c in cast_cards if isinstance(c, Mapping) and _first_text(c.get("код"))
    }
    for code, row in declared_chars.items():
        card = cast_by_code.get(code)
        if not card:
            add("ошибка", "персонажи", f"персонаж из логики не записан в cast.json", entity=code)
            continue
        parent = row.get("_parent_code") or row["родитель"]
        cparent = _first_text(card.get("родитель"))
        rules = _first_text((card.get("карточка") or {}).get("правила"))
        cname = _first_text(card.get("имя"), row["имя"])
        if _CLONE_RE2.search(cname):
            add("ошибка", "персонажи", f"клон/копия в cast.json: {cname!r}", entity=code)
        if parent:
            if cparent != parent:
                add("ошибка", "персонажи", f"дочерний: родитель в карточке {cparent!r} ≠ {parent!r}", entity=code)
            if rules != parent:
                add(
                    "ошибка",
                    "персонажи",
                    f"дочерний: правила карточки {rules!r} должны быть ровно кодом основы {parent!r}",
                    entity=code,
                )
            base_card = cast_by_code.get(parent) or {}
            base_card_attrs = base_card.get("карточка") if isinstance(base_card.get("карточка"), Mapping) else {}
            if (
                _first_text((card.get("карточка") or {}).get("внешность")) == _first_text(base_card_attrs.get("внешность"))
                and _first_text((card.get("карточка") or {}).get("одежда")) == _first_text(base_card_attrs.get("одежда"))
            ):
                add(
                    "предупреждение",
                    "персонажи",
                    "дочерняя вариация полностью копирует внешность/одежду основы — должны быть только отличия",
                    entity=code,
                )
            ent = entity_by_id.get(code)
            if ent is None:
                add("ошибка", "персонажи", "дочерний не записан в Entity(character)", entity=code)
            else:
                erules = _first_text(ent.get("rules"))
                if erules != parent:
                    add("ошибка", "персонажи", f"Entity.rules={erules!r} ≠ код основы {parent!r}", entity=code)
                refs = excel_characters._extract_refs(erules, set(entity_by_id), exclude=code)  # noqa: SLF001
                if parent not in refs:
                    add("ошибка", "персонажи", f"реф-вариация не получит референс основы {parent} (ref_ids={refs})", entity=code)
            if not _first_text(card.get("что_изменилось")):
                add("предупреждение", "персонажи", "в cast.json у дочернего пусто «что_изменилось»", entity=code)
        else:
            if cparent:
                add("ошибка", "персонажи", f"базовая карточка не должна иметь родителя ({cparent!r})", entity=code)
            m = _re.search(r"\bc\d{2,}\b", rules or "")
            if m:
                add(
                    "предупреждение",
                    "персонажи",
                    f"в правилах базовой карточки найдена ссылка на {m.group(0)} — это делает её вариацией",
                    entity=code,
                )
            ent = entity_by_id.get(code)
            if ent is None:
                add("ошибка", "персонажи", "базовый персонаж не записан в Entity(character)", entity=code)
            elif _first_text(ent.get("rules")) != rules:
                add("предупреждение", "персонажи", "Entity.rules и cast.json расходятся", entity=code)
        if not _first_text((card.get("карточка") or {}).get("внешность")):
            add("предупреждение", "персонажи", "пустая внешность в карточке", entity=code)
        # Смешивание: персонаж не должен описываться как локация/предмет.
        look = _first_text((card.get("карточка") or {}).get("внешность"))
        clothes = _first_text((card.get("карточка") or {}).get("одежда"))
        loc_terms = _re.search(
            r"(?i)(на фоне|в храме|на улице|на перекрёстке|в помещении|интерьер|экстерьер|пейзаж|небоскр|портик|колонн)",
            look + " " + clothes,
        )
        if loc_terms:
            add(
                "предупреждение",
                "персонажи",
                f"в карточке персонажа описание локации/фона ({loc_terms.group(0)}) — персонаж не должен смешиваться с местом",
                entity=code,
            )
    for code, card in cast_by_code.items():
        if code not in declared_chars:
            add("предупреждение", "персонажи", f"лишний персонаж в cast.json, нет в логике: {_first_text(card.get('имя'))}", entity=code)
    for code in entity_by_id:
        if code not in cast_by_code:
            add("предупреждение", "персонажи", "Entity(character) есть, а в cast.json нет", entity=code)

    # Актёры/коды в кадрах и составе сцен.
    for no, unit in units_all:
        order = unit.get("порядок")
        fc = _first_text(unit.get("фон_код"))
        if fc and fc != scene_roots.get(no):
            add("ошибка", "локации", f"фон_код {fc!r} ≠ корню сцены {scene_roots.get(no)!r}", where=f"сцена {no}, кадр {order}")
        if _first_text(unit.get("фон_код_исходный")):
            add("ошибка", "локации", f"старый/чужой фон_код {unit.get('фон_код_исходный')!r} заменён на корень", where=f"сцена {no}, кадр {order}")
        for label, raw in (
            ("кто", _first_text(unit.get("кто_код"), unit.get("кто"))),
            ("реплика.кто", _first_text((unit.get("слова") or {}).get("кто"))),
        ):
            val = _first_text(raw)
            if not val:
                continue
            if _CLONE_RE2.search(val) or _collective_parts_in(val, char_names):
                add("ошибка", "персонажи", f"{label}={val!r} — клон/коллектив вместо кода", where=f"сцена {no}, кадр {order}")
            elif val not in declared_chars and val.casefold() not in char_names:
                add("ошибка", "персонажи", f"{label}={val!r} не заявлен в логике", where=f"сцена {no}, кадр {order}")
        for raw in unit.get("предметы") or []:
            val = _first_text(raw)
            if val and val.casefold() not in {r["название"].casefold() for r in declared_items.values()} and val not in declared_items:
                add("ошибка", "предметы", f"предмет {val!r} в кадре не заявлен в нужно.предметы", where=f"сцена {no}, кадр {order}")
    for no, scene in scenes.items():
        if not isinstance(scene, Mapping):
            continue
        n = int(scene.get("номер") or no or 0)
        sc_codes = {_first_text(v) for v in scene.get("персонажи") or [] if _first_text(v)}
        for val in sc_codes:
            if val not in declared_chars and val.casefold() not in char_names:
                add("ошибка", "персонажи", f"в составе сцены незаявленный персонаж {val!r}", where=f"сцена {n}")
        for val in scene.get("предметы") or []:
            v = _first_text(val)
            if v and v.casefold() not in {r["название"].casefold() for r in declared_items.values()} and v not in declared_items:
                add("ошибка", "предметы", f"в составе сцены незаявленный предмет {v!r}", where=f"сцена {n}")

    # ── Предметы ───────────────────────────────────────────────────────────
    produced_names = {_first_text(r.get("название")).casefold(): r for r in items_out if isinstance(r, Mapping)}
    declared_by_name = {r["название"].casefold(): r for r in declared_items.values()}
    for code, row in declared_items.items():
        name = row["название"]
        reason = _non_item_reason(name)
        if reason and not _CLONE_RE2.search(name):
            add("ошибка", "предметы", f"{name!r} не предмет — {reason}", entity=code)
        usages = 0
        special = False
        for no, unit in units_all:
            text = " ".join(
                str(x or "")
                for x in (unit.get("что_делает"), unit.get("акцент"), unit.get("до"), unit.get("после"), unit.get("причина"))
            )
            if name.casefold() in text.casefold() or any(
                _first_text(x).casefold() == name.casefold() for x in (unit.get("предметы") or [])
            ):
                usages += 1
            if name.casefold() in _first_text(unit.get("акцент")).casefold():
                special = True
            if any(_first_text(x).casefold() == name.casefold() for x in (unit.get("предметы") or [])):
                special = True
        row["_usages"] = usages
        if usages < 2 and not special:
            add(
                "предупреждение",
                "предметы",
                f"не показан специально и не используется в 2+ кадрах (упоминаний: {usages})",
                entity=code,
            )
        if name.casefold() not in produced_names:
            add("ошибка", "предметы", f"заявлен в логике, но не описан в items.json: {name!r}", entity=code)
    for pname, row in produced_names.items():
        if pname not in declared_by_name:
            add("ошибка", "предметы", f"описан, но не заявлен в логике: {_first_text(row.get('название'))!r}", entity=_first_text(row.get("код")))
        desc = _first_text(row.get("описание"))
        reason = _non_item_reason(_first_text(row.get("название")))
        if reason:
            add("ошибка", "предметы", f"{_first_text(row.get('название'))!r} — {reason}", entity=_first_text(row.get("код")))
        # «Контур» в строке стиля («чёткий контур») — это про рисунок, не про
        # способность; смешиванием считаем только контуры святилища/Сусаноо.
        mix = _re.search(
            r"(?i)(Мадара|Сукуна|Старуха|Сусаноо|доспех|волос|глинян|машин|седан|автобус|башн|колонн|портал|оград|улиц|перекрёст|храм|территор|святилищ|контур(?:ы|ов)?\s+(?:святилищ|сусаноо|территор))",
            desc,
        )
        if mix:
            add(
                "предупреждение",
                "предметы",
                f"в описании предмета смешаны персонаж/локация/способность ({mix.group(0)}) — описание должно быть только про предмет",
                entity=_first_text(row.get("код")),
            )
        if not desc:
            add("ошибка", "предметы", "пустое описание предмета", entity=_first_text(row.get("код")))
    # Дубли/синонимы.
    all_item_names = list(declared_by_name.values()) + [r for r in items_out if isinstance(r, Mapping)]
    norm_seen: dict[str, str] = {}
    for row in all_item_names:
        nm = _first_text(row.get("название"))
        norm = _re.sub(r"\s+", " ", _re.sub(r"(?i)\s+в\s+ножнах.*$", "", nm)).strip().casefold()
        norm = norm.replace("меча мадары", "меча").replace("меча мадары", "меча")
        if norm in norm_seen and norm_seen[norm] != nm:
            add("предупреждение", "предметы", f"возможный дубль предмета: {norm_seen[norm]!r} и {nm!r}")
        norm_seen[norm] = nm
    counters["предметы_заявлено"] = len(declared_items)
    counters["предметы_описано"] = len(items_out)
    counters["предметы_пропущено"] = len(items_skipped)

    # ── Локации ────────────────────────────────────────────────────────────
    for root in roots:
        if not _LOC_CODE_RE.match(root):
            add("ошибка", "локации", f"некорректный код локации {root!r}")
    for no, root in scene_roots.items():
        if not root:
            add("ошибка", "локации", "у сцены нет кода_локации", where=f"сцена {no}")
    need_places_all: dict[str, dict[str, Any]] = {}
    names_by_code: dict[str, dict[int, str]] = {}
    for skey, scene in scenes.items():
        if not isinstance(scene, Mapping):
            continue
        no = int(scene.get("номер") or skey or 0)
        root = scene_roots.get(no, "")
        need = scene.get("нужно") if isinstance(scene.get("нужно"), Mapping) else {}
        rows = [r for r in (need.get("места") or []) if isinstance(r, Mapping)]
        for row in rows:
            code = location_code(_first_text(row.get("код"), row.get("code")), fallback=root)
            name = _first_text(row.get("название"), row.get("name"))
            if code != root:
                add("ошибка", "локации", f"лишняя локация/зона {name!r} ({code}) при корне сцены {root}", where=f"сцена {no}")
            else:
                need_places_all.setdefault(code, {"код": code, "название": name, "сцены": []})
                if no not in need_places_all[code]["сцены"]:
                    need_places_all[code]["сцены"].append(no)
                if name:
                    names_by_code.setdefault(code, {})[no] = name
        if not any(location_code(_first_text(r.get("код"), r.get("code")), fallback=root) == root for r in rows):
            add("ошибка", "локации", f"корневая локация {root} не заявлена в нужно.места", where=f"сцена {no}")
    for code, row in need_places_all.items():
        if code not in roots:
            add("ошибка", "локации", f"место {row['название']!r} ({code}) не используется как код_локации")
    # Одна локация — одно название во всех сценах; название короткое и
    # каноническое, без времени/света/состояния (они живут в место/обстановке).
    for code, by_scene in names_by_code.items():
        variants: dict[str, tuple[str, list[int]]] = {}
        for no, nm in sorted(by_scene.items()):
            key = nm.casefold()
            if key not in variants:
                variants[key] = (nm, [])
            variants[key][1].append(no)
        if len(variants) > 1:
            parts = "; ".join(
                f"{nm!r} (сцены {', '.join(str(n) for n in nos)})"
                for nm, nos in variants.values()
            )
            add(
                "ошибка",
                "локации",
                f"одна локация {code} имеет разные названия в нужно.места: {parts} — название должно быть одним каноническим во всех сценах",
                entity=code,
            )
        for nm in {v[0] for v in variants.values()}:
            if "," in nm or _time_of_day(nm):
                add(
                    "ошибка",
                    "локации",
                    f"название локации {nm!r} ({code}) содержит время/свет/состояние или несколько частей — нужно короткое каноническое имя",
                    entity=code,
                )
    loc_names: dict[str, str] = {}
    for code in roots:
        row = need_places_all.get(code) or {}
        nm = _first_text(row.get("название"))
        multi = bool(_re.search(r"[;]", nm)) or (
            bool(_re.search(r"(?i)\s+и\s+(улиц|перекр|площад|портик|проход|башн|храм)", nm))
            and not _re.search(r"(?i)(под ней|прилегающ|крыша)", nm)
        )
        if multi:
            add("предупреждение", "локации", f"в названии корня, возможно, несколько мест: {nm!r}", entity=code)
        if nm and nm.casefold() in loc_names:
            add("ошибка", "локации", f"дубль названия локации: {loc_names[nm.casefold()]!r} и {code}", entity=code)
        loc_names[nm.casefold()] = code
    if len(roots) > 5:
        add("предупреждение", "локации", f"корневых локаций {len(roots)} — для аниме-серии проверь, не части ли это одного места (зоны/дубли)")
    if spatial:
        # В spatial-layout-v1.json локации могут иметь собственные id
        # (ruined_temple / shibuya_intersection), а не loc_-коды логики.
        # Проверяем не буквальное совпадение, а группировку: один корень —
        # одна локация, все сцены корня привязаны к одной и той же локации.
        scene_no_to_root = {int(k): v for k, v in scene_roots.items()}
        root_to_locs: dict[str, list[str]] = {}
        loc_to_roots: dict[str, set[str]] = {}
        for no_raw, binding in spatial_scenes.items():
            try:
                no = int(no_raw)
            except Exception:
                continue
            loc_id = _first_text(binding.get("location_id")) if isinstance(binding, Mapping) else ""
            root = scene_no_to_root.get(no)
            if not loc_id or not root:
                continue
            root_to_locs.setdefault(root, [])
            if loc_id not in root_to_locs[root]:
                root_to_locs[root].append(loc_id)
            loc_to_roots.setdefault(loc_id, set()).add(root)
        for code in roots:
            used = root_to_locs.get(code) or []
            if not used:
                add("ошибка", "локации", f"корневая локация {code} не привязана ни к одной локации spatial-layout-v1.json (нода 5)")
            elif len(used) > 1:
                add("ошибка", "локации", f"один корень {code} раздроблен на несколько локаций {used} — это должны быть зоны одного места")
        for loc_id, used_roots in loc_to_roots.items():
            if len(used_roots) > 1:
                add("ошибка", "локации", f"в одной локации {loc_id} смешаны разные корни {sorted(used_roots)}")
        for loc_id in spatial_locs:
            if loc_id not in loc_to_roots:
                add("предупреждение", "локации", f"в spatial-layout-v1.json лишняя локация {loc_id}, её не использует ни одна сцена логики")
        if len(spatial_locs) != len(roots):
            add(
                "предупреждение",
                "локации",
                f"локаций в spatial-layout-v1.json {len(spatial_locs)}, корней в логике {len(roots)}",
            )
        for code, passport in spatial_locs.items():
            desc = ""
            if isinstance(passport, Mapping):
                d = passport.get("description")
                desc = d if isinstance(d, str) else json.dumps(d, ensure_ascii=False) if d else ""
            mix = _re.search(
                r"(?i)(Мадара|Сукуно|Старуха|Сусаноо|меч\b|ножн|клинок|доспех|разрез\b|крови\b)",
                desc,
            )
            if mix:
                add(
                    "предупреждение",
                    "локации",
                    f"в описании локации упомянут персонаж/предмет/способность ({mix.group(0)}) — локация не должна смешиваться с ними",
                    entity=code,
                )
    else:
        add("предупреждение", "локации", "spatial-layout-v1.json ещё нет — локации не проверены на построение (нода 5)")

    # ── Смешивание и аниме-сериал ────────────────────────────────────────────
    item_names_all = {r["название"].casefold() for r in declared_items.values()} | set(produced_names)
    for code, row in declared_chars.items():
        if row["имя"].casefold() in item_names_all:
            add("ошибка", "смешивание", f"{row['имя']!r} одновременно персонаж и предмет", entity=code)
        if row["имя"].casefold() in loc_names:
            add("ошибка", "смешивание", f"{row['имя']!r} одновременно персонаж и локация", entity=code)
    for pname in item_names_all:
        if pname in loc_names:
            add("ошибка", "смешивание", f"{pname!r} одновременно предмет и локация")
    text_all = " ".join(
        str(scene.get("сцена") or "") + " " + str(scene.get("событие") or "")
        for scene in scenes.values()
        if isinstance(scene, Mapping)
    )
    child_names = " ".join(r["имя"].casefold() for r in declared_chars.values() if r["родитель"])
    if _re.search(r"(?i)глинян", text_all) and "глинян" not in child_names:
        add("предупреждение", "аниме", "в сценарии есть глиняное тело Мадары, но нет дочернего персонажа «(глиняное тело)»")
    if _re.search(r"(?i)(ранен|кровь|разрез на боку|белый глаз)", text_all) and not _re.search(r"(?i)(ранен|поврежд)", child_names):
        add("предупреждение", "аниме", "в сценарии есть ранение/повреждённый доспех, но нет дочернего персонажа «(раненый)»")
    if _re.search(r"(?i)поврежд", text_all) and not _re.search(r"(?i)(ранен|поврежд)", child_names):
        add("предупреждение", "аниме", "в сценарии есть повреждённый доспех, но нет дочернего персонажа «(повреждённый доспех)»")
    # Не плодить несколько дочерних одной и той же формы/состояния.
    child_rows = [r for r in declared_chars.values() if r["родитель"]]
    if len(child_rows) > 4:
        add(
            "предупреждение",
            "персонажи",
            f"дочерних вариаций {len(child_rows)} — проверь, не раздроблено ли одно состояние на несколько карточек",
        )
    by_state: dict[str, list[str]] = {}
    for r in child_rows:
        st = r["имя"].split("(")[-1].rstrip(")").casefold() if "(" in r["имя"] else ""
        key = (r["родитель"], st)
        by_state.setdefault(key, []).append(r["код"])
    for (_parent, st), codes in by_state.items():
        if len(codes) > 1:
            add(
                "предупреждение",
                "персонажи",
                f"несколько дочерних с одинаковым состоянием {st!r} ({', '.join(codes)}) — одна форма = одна карточка",
            )
    if not declared_items:
        add("предупреждение", "предметы", "в логике не осталось ни одного предмета — проверь, что меч/ножны не потеряны")
    counters.update(
        {
            "сцен": len(scenes),
            "единиц": len(units_all),
            "персонажи_логика": len(declared_chars),
            "персонажи_cast": len(cast_cards),
            "персонажи_entity": len(entity_by_id),
            "персонажи_дочерние": sum(1 for r in declared_chars.values() if r["родитель"]),
            "локации_корни": len(roots),
            "локации_spatial": len(spatial_locs),
            "персонажи_в_кадрах": len({_first_text(u.get("кто_код")) for _, u in units_all if _first_text(u.get("кто_код"))}),
        }
    )

    errors = [p for p in problems if p["уровень"] == "ошибка"]
    warns = [p for p in problems if p["уровень"] == "предупреждение"]
    now = datetime.now(timezone(timedelta(hours=3))).isoformat(timespec="seconds")
    report = {
        "версия": "logic-audit-1",
        "создано": now,
        "project_id": getattr(project, "id", None),
        "node_key": node_key,
        "итог": {"ошибок": len(errors), "предупреждений": len(warns), "всего": len(problems)},
        "счётчики": counters,
        "проблемы": problems,
        "области": {
            "персонажи": len([p for p in problems if p["область"] == "персонажи"]),
            "предметы": len([p for p in problems if p["область"] == "предметы"]),
            "локации": len([p for p in problems if p["область"] == "локации"]),
            "смешивание": len([p for p in problems if p["область"] == "смешивание"]),
            "аниме": len([p for p in problems if p["область"] == "аниме"]),
        },
        "источники": {
            "логика": logic_key,
            "персонажи": cast_key,
            "предметы": items_key,
            "локации": loc_key,
            "spatial": str(spatial_path) if spatial_path.is_file() else "",
        },
    }
    artifact = apply.save_artifact(project, node_key, "logic-audit-report.json", report)
    reports_dir = Path(project.data_dir) / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    md_path = reports_dir / "logic-audit-report.md"
    html_path = reports_dir / "logic-audit-report.html"
    md_lines = [
        f"# Проверка логики — проект #{getattr(project, 'id', '?')}",
        "",
        f"Создано: {now}",
        f"**Итог: ошибок {len(errors)}, предупреждений {len(warns)}**",
        "",
        "## Счётчики",
        "",
    ]
    for key, value in counters.items():
        md_lines.append(f"- {key}: {value}")
    md_lines += ["", "## Проблемы", ""]
    if not problems:
        md_lines.append("Проблем не найдено.")
    else:
        md_lines.append("| Уровень | Область | Где | Сущность | Сообщение |")
        md_lines.append("|---|---|---|---|---|")
        for p in problems:
            md_lines.append(
                f"| {p['уровень']} | {p['область']} | {p.get('где','')} | {p.get('сущность','')} | {p['сообщение'].replace('|','\\|')} |"
            )
    md_lines += ["", "## Проверки", ""]
    md_lines += [
        "- персонажи: коллективы, клоны/копии, дочерние через родителя, правила=код основы, референс основы;",
        "- предметы: только реальные самостоятельные вещи; части локаций/персонажей/способностей отсеяны; количество заявлено = описано;",
        "- локации: одна корневая локация на сцену, фон_код = корень, без дублей/старых кодов;",
        "- смешивание: один объект не персонаж+предмет/локация;",
        "- аниме-сериал: клоны/формы/способности разведены по правилам.",
    ]
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    rows_html = "".join(
        f"<tr><td>{_esc(p['уровень'])}</td><td>{_esc(p['область'])}</td><td>{_esc(p.get('где',''))}</td>"
        f"<td>{_esc(p.get('сущность',''))}</td><td>{_esc(p['сообщение'])}</td></tr>"
        for p in problems
    )
    html_path.write_text(
        "<!doctype html><html lang='ru'><meta charset='utf-8'><title>Проверка логики</title>"
        "<style>body{font-family:system-ui,Segoe UI,Arial;margin:24px;background:#101716;color:#e6edf3}"
        "table{border-collapse:collapse;width:100%;font-size:13px}td,th{border:1px solid #2a3a37;padding:6px 8px;vertical-align:top}"
        "th{background:#173c36}.err{color:#ff8a8a}.warn{color:#ffd479}h1{font-size:20px}</style>"
        f"<h1>Проверка логики — проект #{_esc(str(getattr(project, 'id', '?')))}</h1>"
        f"<p>Ошибок: <b class='err'>{len(errors)}</b>, предупреждений: <b class='warn'>{len(warns)}</b></p>"
        "<table><tr><th>Уровень</th><th>Область</th><th>Где</th><th>Сущность</th><th>Сообщение</th></tr>"
        f"{rows_html if rows_html else '<tr><td colspan=5>Проблем не найдено.</td></tr>'}</table></html>",
        encoding="utf-8",
    )
    gate = "fail" if errors else ("warn" if warns else "pass")
    return NodeResult(
        gate_status=gate,
        reply_text=(
            f"Проверка логики: ошибок {len(errors)}, предупреждений {len(warns)}; "
            f"персонажи {len(declared_chars)} (дочерних {counters['персонажи_дочерние']}), "
            f"предметы {len(declared_items)} заявлено / {len(items_out)} описано, "
            f"локации {len(roots)} корней; отчёт: reports/logic-audit-report.md"
        ),
        output_paths=[artifact, md_path, html_path],
    )


async def _run_audit(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Финальная проверка после Шотов: мягкий ремонт и HTML-отчёт."""
    from app.services.plan_cinema import shots_audit

    result = await shots_audit.run(session, project, node_key=node_key)
    return NodeResult(
        reply_text=str(result.get("reply_text") or "проверка шотов завершена"),
        output_paths=[Path(path) for path in (result.get("output_paths") or [])],
    )


async def _run_audit_llm(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Проверка Шотов через LLM по актуальной схеме units.

    Прежний ``shots_audit`` правил кадры кодом и выдавал HTML-отчёт без
    проверки смысла/камеры моделью.  Штатный ``shots_qc_plan_ru`` написан
    под старую схему кадров (без ``съемка``/``пространство``) и массово
    бракует актуальные шоты, поэтому у «Проверки Шотов» свой промт
    ``shots_audit_units_ru`` и входы Логики/Пространства.  Отчёт только
    читает данные; кадры не меняются.  Кодовый ``shots_audit`` остаётся
    для ``audit_lf``.
    """
    path, verdicts, violations_total = await _audit_pass(
        session, project, node_key=node_key
    )
    failed = [row for row in verdicts if row["verdict"] == "fail"]
    warn = [row for row in verdicts if row["verdict"] == "warn"]
    if failed:
        codes = sorted({str(v.get("code") or "?") for v in violations_total})
        logger.error(
            "[#%s] %s: Проверка Шотов fail в сценах %s — коды %s, замечаний %s",
            getattr(project, "id", "?"),
            node_key,
            [row["номер"] for row in failed],
            codes,
            len(violations_total),
        )
    return NodeResult(
        reply_text=(
            f"Проверка Шотов (LLM): сцен {len(verdicts)}, pass "
            f"{sum(1 for v in verdicts if v['verdict'] == 'pass')}, warn {len(warn)}, "
            f"fail {len(failed)}, замечаний {len(violations_total)}"
        ),
        output_paths=[path],
    )


_AUDIT_SHOT_FIELDS = (
    "id", "порядок", "логика_ids", "действие", "кто_где", "позы",
    "реплики", "реплики_ids", "пространство", "съемка", "предметы",
    "звук", "эмоции", "фон_код", "место",
)


_INTEGRITY_VISUAL_HINTS = (
    "кож", "доспех", "брон", "рубищ", "шлем", "одежд", "болезн", "черн",
    "золот", "сер", "пепель", "шрам", "кров", "наг", "обнаж", "плащ",
    "капюш", "маск", "лиц", "волос", "мех", "пластин", "броня", "брони",
    "досп", "тело", "торс", "груд", "рука", "ладо", "глаз", "взгляд",
)


def _integrity_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _integrity_visual_state(unit: Mapping[str, Any]) -> dict[str, str]:
    """Короткие визуально значимые состояния звена (не вся геометрия)."""
    out: dict[str, str] = {}
    for side in ("до", "после"):
        raw = unit.get(side)
        if not isinstance(raw, Mapping):
            continue
        field = raw.get("поза") or raw.get("состояние") or raw.get("занятие")
        text = _integrity_text(field)
        if text and any(hint in text.lower() for hint in _INTEGRITY_VISUAL_HINTS):
            out[side] = text
    return out


def _integrity_logic_units(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for unit in record.get("единицы") or []:
        if not isinstance(unit, Mapping):
            continue
        row: dict[str, Any] = {}
        for key in (
            "порядок", "тип", "кто", "кто_код", "субъект",
            "что_делает", "акцент", "зритель_понимает",
        ):
            value = unit.get(key)
            if value not in (None, ""):
                row[key] = _integrity_text(value) if isinstance(value, str) else value
        items = [
            {
                "название": _integrity_text(item.get("название") if isinstance(item, Mapping) else item),
                "код": item.get("код") if isinstance(item, Mapping) else None,
            }
            for item in (unit.get("предметы") or [])
        ]
        if items:
            row["предметы"] = items
        visual = _integrity_visual_state(unit)
        if visual:
            row["состояния"] = visual
        out.append(row)
    return sorted(out, key=lambda row: int(row.get("порядок") or 0))


def _integrity_shot_codes(shot: Mapping[str, Any]) -> list[str]:
    blob = f"{shot.get('кто_где') or ''} {shot.get('позы') or ''}"
    return sorted({str(code) for code in re.findall(r"\bc\d{2,}\b", blob)})


def _integrity_camera_codes(shot: Mapping[str, Any]) -> list[str]:
    camera = shot.get("съемка")
    codes: set[str] = set()
    if isinstance(camera, Mapping):
        for side in ("начало", "конец"):
            endpoint = camera.get(side)
            if not isinstance(endpoint, Mapping):
                continue
            for row in endpoint.get("видимые") or []:
                if isinstance(row, Mapping) and row.get("код"):
                    codes.add(str(row["код"]))
    return sorted(codes)


def _integrity_shot_appearances(shot: Mapping[str, Any]) -> dict[str, str]:
    """Явные appearance из пространства шота: кто во что переоделся/изменился."""
    out: dict[str, str] = {}
    space = shot.get("пространство")
    if not isinstance(space, Mapping):
        return out
    initial = space.get("initial")
    if isinstance(initial, Mapping):
        for code, state in initial.items():
            if isinstance(state, Mapping) and state.get("appearance"):
                out[str(code)] = str(state["appearance"])
    changes = space.get("changes")
    if isinstance(changes, list):
        for change in changes:
            if not isinstance(change, Mapping):
                continue
            if str(change.get("field") or "") != "appearance":
                continue
            code = str(change.get("entity") or "")
            new = str(change.get("to") or change.get("after") or "")
            if code and new:
                out[code] = new
    return out


def _integrity_space_codes(
    card: Mapping[str, Any],
) -> tuple[list[str], list[str]]:
    chars: set[str] = set()
    items: set[str] = set()
    for side in ("до", "после"):
        section = card.get(side)
        if not isinstance(section, Mapping):
            continue
        for person in section.get("персонажи") or []:
            if isinstance(person, Mapping) and person.get("код"):
                chars.add(str(person["код"]))
        for item in section.get("предметы") or []:
            if isinstance(item, Mapping) and item.get("код"):
                items.add(str(item["код"]))
    return sorted(chars), sorted(items)


def _integrity_item_registry(rows: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for entity in rows:
        attrs = entity.attrs if isinstance(entity.attrs, Mapping) else {}
        out.append(
            {
                "код": str(entity.code or ""),
                "название": str(entity.name or attrs.get("название") or ""),
                "описание": _integrity_text(attrs.get("описание") or attrs.get("description")),
                "кадры": list(attrs.get("кадры") or []),
            }
        )
    return sorted(out, key=lambda row: row["код"])


async def _run_integrity(
    session: Any, project: Any, *, node_key: str
) -> NodeResult:
    """Смысловая целостность сценария: дыры, дополнения, план правок.

    Нода читает сцены, Логику, реестры и Пространство, но **не меняет**
    данные: она возвращает отчёт ``scenario_integrity_report.json`` с
    проблемами, недостающими персонажами/вариантами/предметами и указанием
    профильной ноды-владельца. Это исходный данные для следующего проходa
    ремонта. Важно: поля ``съемка``/камера здесь не проверяются — для них
    есть «Проверка Шотов» и «Камера».
    """
    apply = _apply()
    try:
        from app.services.plan_cinema import node_tasks

        # Новый проход всегда начинает с чистого списка заданий: старые
        # задания уже отработали или устарели, иначе цикл не сойдётся.
        node_tasks.clear(project)
    except Exception:  # noqa: BLE001 — без файла заданий сам отчёт всё равно нужен
        logger.exception("[#%s] integrity: не удалось очистить задания", getattr(project, "id", "?"))
    scenes = await apply.load_scenes(session, project)
    if not scenes:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет сцен — сначала «Сцены по плану»"
        )
    characters = await apply.load_characters(session, project)
    registry = _registry_list(characters)
    by_code = {str(card.get("id") or ""): card for card in registry}
    # Предметы: активный реестр Entity(prop). Описание даёт понимание, что уже
    # существует, а коды из карточек Пространства показывают пропуски в реестре.
    try:
        from sqlalchemy import select

        from app.models import Entity
        from app.services.db_v2 import entity_is_archived

        rows = list(
            (
                await session.execute(
                    select(Entity).where(
                        Entity.project_id == project.id,
                        Entity.type.in_(["prop", "item"]),
                    )
                )
            ).scalars()
        )
        item_rows = _integrity_item_registry(
            [row for row in rows if not entity_is_archived(row)]
        )
    except Exception:  # noqa: BLE001 — без реестра предметов отчёт всё равно полезен
        logger.exception("[#%s] integrity: не удалось прочитать реестр предметов", getattr(project, "id", "?"))
        item_rows = []
    item_codes = {str(row.get("код") or ""): row for row in item_rows}

    space_artifact: Mapping[str, Any] = {}
    space_path = (
        Path(project.data_dir) / "excel_gpt_uploads"
        / _BY_KIND["space"].node_id / "space_frames.json"
    )
    if space_path.is_file():
        try:
            loaded = json.loads(space_path.read_text(encoding="utf-8"))
            space_artifact = loaded.get("сцены") if isinstance(loaded, Mapping) else {}
        except (OSError, ValueError):
            space_artifact = {}

    spatial_plan: Mapping[str, Any] = {}
    spatial_path = Path(project.data_dir) / "spatial-layout-v1.json"
    if spatial_path.is_file():
        try:
            spatial_plan = json.loads(spatial_path.read_text(encoding="utf-8")).get("plan") or {}
        except (OSError, ValueError):
            spatial_plan = {}

    scene_dossier: list[dict[str, Any]] = []
    continuity_findings: list[dict[str, Any]] = []
    for frame in scenes:
        scene = _scene_dict(frame)
        number = int(scene["номер"])
        attrs = getattr(frame, "attrs", None) or {}
        logic = attrs.get("логика_сцены") if isinstance(attrs.get("логика_сцены"), Mapping) else {}
        record: Mapping[str, Any] = {}
        raw_scenes = logic.get("сцены") if isinstance(logic, Mapping) else None
        if isinstance(raw_scenes, list):
            record = next(
                (
                    item for item in raw_scenes
                    if isinstance(item, Mapping) and int(item.get("номер") or 0) == number
                ),
                {},
            )
        elif isinstance(raw_scenes, Mapping):
            record = raw_scenes.get(str(number)) or raw_scenes.get(number) or {}
        cards = attrs.get(shot_inputs.SPACE_ATTR)
        if not isinstance(cards, list) or not cards:
            entry = space_artifact.get(str(number)) if isinstance(space_artifact, Mapping) else None
            if isinstance(entry, Mapping):
                cards = entry.get("кадры") or []
            elif isinstance(entry, list):
                cards = entry
            else:
                cards = []
        binding = (spatial_plan.get("scenes") or {}).get(str(number)) or {}
        passport = (spatial_plan.get("locations") or {}).get(binding.get("location_id"))
        card_chars: set[str] = set()
        card_items: set[str] = set()
        for card in cards or []:
            if not isinstance(card, Mapping):
                continue
            chars, items = _integrity_space_codes(card)
            card_chars.update(chars)
            card_items.update(items)
        speech = _speech_of(frame)
        participants = []
        for code in scene.get("персонажи") or []:
            card = by_code.get(code) or {}
            participants.append(
                {"код": code, "имя": str(card.get("имя") or "?")}
            )
        item_names = []
        for raw in scene.get("предметы") or []:
            if isinstance(raw, Mapping):
                item_names.append(
                    {
                        "название": _integrity_text(raw.get("название") or raw.get("name") or raw.get("предмет") or raw),
                        "код": raw.get("код"),
                    }
                )
            else:
                item_names.append({"название": _integrity_text(raw)})
        shots = _frames_of(frame)
        from app.services.plan_cinema.shot_continuity import shot_continuity_problems

        continuity_findings.extend(
            shot_continuity_problems(shots, scene_number=number)
        )
        shot_rows = [
            {
                "id": str(shot.get("id") or ""),
                "видимые_коды": _integrity_shot_codes(shot),
                "камера_видимые_коды": _integrity_camera_codes(shot),
                "внешность": _integrity_shot_appearances(shot),
                "логика_ids": list(shot.get("логика_ids") or []),
            }
            for shot in shots
        ]
        scene_dossier.append(
            {
                "номер": number,
                "место": scene.get("место"),
                "событие": scene.get("событие"),
                "сцена": scene.get("сцена"),
                "персонажи": participants,
                "предметы": item_names,
                "речь": speech,
                "логика": _integrity_logic_units(record),
                "шоты": shot_rows,
                "паспорт_локации": passport,
                "карточки_пространства": {
                    "персонажи_коды": sorted(card_chars),
                    "предметы_коды": sorted(card_items),
                    "неизвестные_коды_предметов": sorted(
                        code for code in card_items if code not in item_codes
                    ),
                },
            }
        )

    master = _read_master(project, node_key, _BY_KIND["integrity"])
    # Провайдер режет слишком длинный ответ: один глобальный вызов на 31 сцену
    # уже давал обрыв. Спрашиваем пакетами; реестр одинаковый во всех пакетах,
    # чтобы варианты/коды проверялись в каждом, а сцены не смешиваются.
    batch_size = max(1, int(os.environ.get("PLAN_CINEMA_INTEGRITY_BATCH") or 6))
    batches = [
        scene_dossier[start:start + batch_size]
        for start in range(0, len(scene_dossier), batch_size)
    ]
    total_batches = len(batches)

    async def _ask_batch(index: int, batch: list[dict[str, Any]]) -> dict[str, Any]:
        prompt = _render(
            master,
            сцены=_json(batch),
            реестр_персонажи=_json(registry),
            реестр_предметы=_json(item_rows),
            число_сцен=str(len(batch)),
            номер_пакета=str(index),
            всего_пакетов=str(total_batches),
        )
        payload = await _ask_json(
            project,
            node_key,
            prompt,
            "Отчёт о смысловой целостности сценария: проблемы, недостающие данные, план правок.",
        )
        if not isinstance(payload.get("проблемы"), list):
            raise RuntimeError(
                f"#{getattr(project, 'id', '?')} {node_key}: пакет {index} — "
                "ответ без списка «проблемы»"
            )
        return {"пакет": index, "payload": payload}

    size, stagger = _parallel_limits(project)
    batch_results: list[dict[str, Any]] = []
    for start in range(0, len(batches), size):
        group = list(enumerate(batches, start=1))[start:start + size]
        batch_results.extend(
            await asyncio.gather(*(_ask_batch(index, batch) for index, batch in group))
        )
        if start + size < len(batches) and stagger > 0:
            await asyncio.sleep(stagger)

    problems: list[dict[str, Any]] = []
    seen_problems: set[tuple[Any, ...]] = set()
    additions: dict[str, list[Any]] = {"персонажи": [], "предметы": [], "сцены": []}
    seen_additions: dict[str, set[str]] = {key: set() for key in additions}
    checked: list[Any] = []
    insufficient: list[Any] = []
    for result in sorted(batch_results, key=lambda row: row["пакет"]):
        payload = result["payload"]
        for row in payload.get("проблемы") or []:
            if not isinstance(row, Mapping):
                continue
            signature = (
                str(row.get("категория") or ""),
                tuple(row.get("сцены") or []),
                str(row.get("код") or ""),
                str(row.get("что_не_так") or "")[:160],
            )
            if signature in seen_problems:
                continue
            seen_problems.add(signature)
            problems.append(dict(row))
        raw_additions = payload.get("добавления")
        if isinstance(raw_additions, Mapping):
            for key in additions:
                for row in raw_additions.get(key) or []:
                    text = json.dumps(row, ensure_ascii=False, sort_keys=True)
                    if text not in seen_additions[key]:
                        seen_additions[key].add(text)
                        additions[key].append(row)
        for item in payload.get("проверено") or []:
            if item not in checked:
                checked.append(item)
        for item in payload.get("недостаточно_данных") or []:
            if item not in insufficient:
                insufficient.append(item)
    tech_counts: dict[str, Any] = {}
    tech_reported = 0
    try:
        from app.services.plan_cinema import integrity_tech

        tech = await integrity_tech.scan(session, project)
        tech_counts = dict(tech.get("counts") or {})
        tech_reported = len(tech.get("problems") or [])
        known_codes = {str(row.get("код") or "") for row in problems}
        for row in tech.get("problems") or []:
            row_code = str(row.get("код") or "")
            if row_code and row_code not in known_codes:
                problems.append(row)
                known_codes.add(row_code)
        if tech.get("problems"):
            checked.append(
                "Техническая сверка реестров, составов сцен, локаций и реплик выполнена кодом; "
                f"замечаний: {len(tech.get('problems') or [])}."
            )
    except Exception:  # noqa: BLE001 - кодовая сверка не должна ронять LLM-отчёт
        logger.exception(
            "[#%s] %s: техническая сверка не выполнена", getattr(project, "id", "?"), node_key
        )
    existing_codes = {str(row.get("код") or "") for row in problems}
    for finding in continuity_findings:
        kind = str(finding.get("kind") or "")
        scene_no = finding.get("scene")
        from_shot = str(finding.get("from_shot") or "")
        to_shot = str(finding.get("to_shot") or "")
        character = str(finding.get("character") or "")
        marker = "LOST" if kind == "person_lost" else "MOVE"
        problem_code = (
            f"SHOT_CONT_{marker}_{scene_no}_{from_shot}_{to_shot}_{character}"
            .replace("→", "_")
        )
        if problem_code in existing_codes:
            continue
        existing_codes.add(problem_code)
        if kind == "person_lost":
            expected = (
                f"Персонаж {character} должен оставаться в кадре {to_shot} "
                "или его уход должен быть описан действием."
            )
        else:
            expected = (
                f"Добавить в действие {from_shot} или {to_shot} перемещение "
                f"персонажа {character} либо оставить его на прежнем месте."
            )
        problems.append(
            {
                "код": problem_code,
                "категория": "разрыв_логики",
                "нода_владелец": "Шоты",
                "сцены": [scene_no] if scene_no is not None else [],
                "шоты": [from_shot, to_shot],
                "что_не_так": str(finding.get("detail") or ""),
                "что_должно_быть": expected,
                "доказательство": str(finding.get("evidence") or ""),
                "важность": "высокая",
                "источник": "код",
            }
        )
    if continuity_findings:
        checked.append(
            "Покадровая непрерывность персонажей (по шотам) проверена кодом; "
            f"замечаний: {len(continuity_findings)}."
        )
    artifact = apply.save_artifact(
        project,
        node_key,
        ARTIFACT_INTEGRITY,
        {
            "проблемы": problems,
            "добавления": additions,
            "проверено": checked,
            "недостаточно_данных": insufficient,
            "источник": "LLM+код",
            "схема": "scenario_integrity_v2",
            "техническая_сверка": {
                "счётчики": tech_counts,
            },
            "пакетов": total_batches,
            "размер_пакета": batch_size,
            "проверено_количества": {
                "сцен": len(scene_dossier),
                "персонажей": len(registry),
                "предметов": len(item_rows),
                "шотов": sum(len(row["шоты"]) for row in scene_dossier),
            },
        },
    )
    reply = (
        f"Целостность сценария: сцен {len(scene_dossier)}, пакетов {total_batches}, "
        f"проблем {len(problems)}, новых персонажей/вариантов "
        f"{len(additions['персонажи'])}, предметов {len(additions['предметы'])}; "
        f"тех-замечаний {tech_reported}; отчёт {Path(artifact).name}"
    )
    logger.info("[#%s] %s: %s", getattr(project, "id", "?"), node_key, reply)
    return NodeResult(reply_text=reply, output_paths=[Path(artifact)])


def _character_code_number(code: Any) -> int:
    match = re.fullmatch(r"c(\d+)", str(code or "").strip())
    return int(match.group(1)) if match else 0


async def _run_repair_integrity(
    session: Any, project: Any, *, node_key: str
) -> NodeResult:
    """Написать задания профильным нодам по отчёту «Целостности».

    Данные проекта эта нода сама не меняет. Она превращает отчёт в адресные
    задачи ``integrity-tasks.json``; каждая профильная нода при следующем
    запуске получает только свои задачи в промт и исправляет свою часть.
    """
    apply = _apply()
    integrity_report = apply.read_artifact(
        project, _BY_KIND["integrity"].node_id, ARTIFACT_INTEGRITY
    )
    if not isinstance(integrity_report, Mapping):
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет отчёта «Целостности сценария»; "
            "сначала запусти эту ноду"
        )
    from app.services.plan_cinema import node_tasks

    tasks = node_tasks.compile_from_report(integrity_report)
    # Полные профильные ноды «Персонажи»/«Предметы» пишут реестр целиком.
    # Перед задачами на изменения кладём снимок текущего реестра как задание
    # «сохранить»: так задача не превращается в wipe чужих карточек.
    try:
        registry = _registry_list(await apply.load_characters(session, project))
        items = getattr(project, "item_descriptions", None) or []
        tasks = node_tasks.preservation_tasks(registry, items) + tasks
    except Exception:  # noqa: BLE001 — задания всё равно важнее
        logger.exception("[#%s] repair: не удалось собрать сохранение реестров", getattr(project, "id", "?"))
    node_tasks.save(project, tasks)
    artifact = apply.save_artifact(
        project,
        node_key,
        ARTIFACT_INTEGRITY_TASKS,
        {
            "источник": "Штаб целостности",
            "схема": "plan_cinema_integrity_tasks_v1",
            "заданий": len(tasks),
            "по_нодам": {
                kind: sum(1 for task in tasks if task.get("kind") == kind)
                for kind in sorted({str(task.get("kind") or "") for task in tasks})
            },
            "задачи": tasks,
            "задания_для_нод": str(node_tasks.task_path(project)),
            "отчёт_целостности": str(
                apply.artifact_path(
                    project, _BY_KIND["integrity"].node_id, ARTIFACT_INTEGRITY
                )
            ),
        },
    )
    by_kind: dict[str, int] = {}
    for task in tasks:
        by_kind[str(task.get("kind") or "?")] = by_kind.get(str(task.get("kind") or "?"), 0) + 1
    detail = ", ".join(f"{kind}:{count}" for kind, count in sorted(by_kind.items())) or "нет"
    reply = (
        f"Задания целостности: {len(tasks)} ({detail}); файл {Path(artifact).name}"
    )
    logger.info("[#%s] %s: %s", getattr(project, "id", "?"), node_key, reply)
    return NodeResult(reply_text=reply, output_paths=[Path(artifact)])


async def _apply_shot_continuity_repair(project: Any, *, node_key: str) -> dict[str, Any]:
    """Дописать в шоты уход/перемещение по свежим кодовым находкам.

    Детектор пересчитывается здесь по текущим шотам: ремонт не зависит от
    того, обновлён ли отчёт целиком, и не чинит уже закрытые пары.
    """
    from app.db import SessionLocal
    from app.models import Project
    from app.services.plan_cinema.patch_repair import apply_manifest, verify_manifest
    from app.services.plan_cinema.shot_continuity import (
        shot_continuity_problems,
        shot_continuity_repair_manifest_from_findings,
    )

    apply = _apply()
    project_id = int(project.id)
    findings: list[dict[str, Any]] = []
    async with SessionLocal() as scan_session:
        fresh = await scan_session.get(Project, project_id)
        if fresh is None:
            raise RuntimeError(f"{node_key}: проект исчез перед проверкой шотов")
        for frame in await apply.load_scenes(scan_session, fresh):
            number = int(_scene_dict(frame)["номер"])
            findings.extend(shot_continuity_problems(_frames_of(frame), scene_number=number))
    manifest = shot_continuity_repair_manifest_from_findings(findings)
    patches = manifest.get("patches") or []
    if not patches:
        return {"патчей": 0, "операций": 0, "находок": len(findings), "сцены": []}

    async with SessionLocal() as manifest_session:
        fresh = await manifest_session.get(Project, project_id)
        if fresh is None:
            raise RuntimeError(f"{node_key}: проект исчез перед ремонтом шотов")
        report = await apply_manifest(manifest_session, fresh, manifest, dry_run=False)
        await manifest_session.commit()

    async with SessionLocal() as check_session:
        fresh = await check_session.get(Project, project_id)
        if fresh is None:
            raise RuntimeError(f"{node_key}: проект исчез после ремонта шотов")
        problems = await verify_manifest(check_session, fresh, manifest)
        if problems:
            raise RuntimeError(
                f"#{project_id} {node_key}: ремонт шотов не подтверждён "
                f"({len(problems)} расхождений): " + "; ".join(problems[:6])
            )

    scenes = sorted(
        {
            int(op.get("scene"))
            for patch in patches
            for op in patch.get("operations") or []
            if isinstance(op, Mapping) and op.get("scene") is not None
        }
    )
    result = {
        "патчей": len(patches),
        "операций": report.operations,
        "находок": len(findings),
        "сцены": scenes,
    }
    logger.info(
        "[#%s] %s: ремонт шотов — патчей %s, операций %s, находок %s, сцены %s",
        project_id,
        node_key,
        result["патчей"],
        result["операций"],
        result["находок"],
        scenes,
    )
    return result


async def _run_repair_integrity_apply(
    session: Any, project: Any, *, node_key: str
) -> NodeResult:
    """Применить ремонт данных по отчёту «Целостности».

    Нода сама строит манифест патчей из отчёта и применяет его. После
    коммита проверка читает свежую сессию: если поле не записалось, нода
    падает, а не сообщает об успехе.
    """
    from app.db import SessionLocal
    from app.models import Project

    from app.services.plan_cinema import integrity_full_repair, integrity_repair
    from app.services.plan_cinema.patch_repair import (
        PatchError,
        apply_manifest,
        verify_manifest,
    )

    apply = _apply()
    integrity_report = apply.read_artifact(
        project, _BY_KIND["integrity"].node_id, ARTIFACT_INTEGRITY
    )
    if not isinstance(integrity_report, Mapping):
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет отчёта «Целостности сценария»; "
            "сначала запусти эту ноду"
        )
    if integrity_full_repair.duplicate_item_codes(integrity_report):
        return await _run_repair_integrity_apply_duplicate_cleanup(
            project, node_key=node_key, integrity_report=integrity_report
        )
    if isinstance(integrity_report.get("техническая_сверка"), Mapping):
        return await _run_repair_integrity_apply_full(
            project, node_key=node_key, integrity_report=integrity_report
        )
    problems = {
        str(p.get("код") or "").strip()
        for p in (integrity_report.get("проблемы") or [])
        if isinstance(p, Mapping) and str(p.get("код") or "").strip()
    }
    if problems & integrity_repair.DEEP_REPORT_KEYS:
        manifest = await integrity_repair.build_deep_repair_manifest(
            session, project, integrity_report
        )
    else:
        manifest = await integrity_repair.build_repair_manifest(
            session, project, integrity_report
        )
    patches = manifest.get("patches") or []
    from app.services.plan_cinema import integrity_tech

    project_id = int(project.id)
    tech_before = await integrity_tech.scan(session, project)
    if not patches and not tech_before.get("fixable"):
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: отчёт не содержит исправимых "
            "добавлений/правил и технических расхождений; нода не будет молча писать "
            "пустой ремонт"
        )
    report_ops = 0
    if patches:
        try:
            report = await apply_manifest(session, project, manifest, dry_run=False)
            # Фиксируем ремонт до отдельной проверки: именно коммит мог потеряться
            # при старой реализации, когда JSON менялся "на месте".
            await session.commit()
        except (PatchError, ValueError, TypeError):
            await session.rollback()
            raise
        report_ops = report.operations
        async with SessionLocal() as check_session:
            fresh_project = await check_session.get(Project, project_id)
            if fresh_project is None:
                raise RuntimeError(f"{node_key}: проект исчез после ремонта")
            verify_problems = await verify_manifest(check_session, fresh_project, manifest)
            if verify_problems:
                raise RuntimeError(
                    f"#{project_id} {node_key}: ремонт не подтверждён "
                    f"({len(verify_problems)} расхождений): "
                    + "; ".join(verify_problems[:8])
                )
    # Детерминированная часть ремонта: реестры, составы сцен, локации, реплики.
    # Делаем отдельной сессией: манифест LLM уже закоммичен, а тут нужен свежий
    # объект проекта и собственный коммит.
    async with SessionLocal() as tech_session:
        tech_project = await tech_session.get(Project, project_id)
        if tech_project is None:
            raise RuntimeError(f"{node_key}: проект исчез перед технической сверкой")
        tech_report = await integrity_tech.reconcile(tech_session, tech_project)
        await tech_session.commit()
    async with SessionLocal() as check_session:
        fresh_project = await check_session.get(Project, project_id)
        if fresh_project is None:
            raise RuntimeError(f"{node_key}: проект исчез после ремонта")
        tech_after = await integrity_tech.scan(check_session, fresh_project)
        if tech_after.get("fixable"):
            raise RuntimeError(
                f"#{project_id} {node_key}: техническая сверка не завершена, остались "
                f"исправимые расхождения: {json.dumps(tech_after.get('counts') or {}, ensure_ascii=False)}"
            )
        continuity_stats = await _apply_shot_continuity_repair(
            fresh_project, node_key=node_key
        )
        artifact = apply.save_artifact(
            fresh_project,
            node_key,
            ARTIFACT_INTEGRITY_REPAIR,
            {
                "источник": "Нода ремонта целостности",
                "схема": "plan_cinema_integrity_repair_v1",
                "отчёт_целостности": str(
                    apply.artifact_path(
                        fresh_project,
                        _BY_KIND["integrity"].node_id,
                        ARTIFACT_INTEGRITY,
                    )
                ),
                "манифест": manifest,
                "патчей": len(patches),
                "операций": report_ops,
                "проверка": {"ok": True, "проблем": 0},
                "непрерывность_шотов": continuity_stats,
                "техническая_сверка": {
                    "до": tech_before.get("counts") or {},
                    "исполнено": tech_report,
                    "после": tech_after.get("counts") or {},
                },
            },
        )
    reply = (
        f"Ремонт целостности применён: патчей {len(patches)}, операций {report_ops}; "
        f"шоты-непрерывность: патчей {continuity_stats.get('патчей', 0)}, "
        f"находок {continuity_stats.get('находок', 0)}; "
        f"тех-сверка: персонажей +{len(tech_report.get('добавлено_персонажей') or [])}, "
        f"предметов +{len(tech_report.get('добавлено_предметов') or [])}, "
        f"архив персонажей {tech_report.get('архивировано_персонажей', 0)}, "
        f"сцен-состав {tech_report.get('затронуто_сцен_состав', 0)}, "
        f"осталось тех-проблем {tech_report.get('осталось_проблем', 0)}; "
        f"отчёт {Path(artifact).name}"
    )
    logger.info("[#%s] %s: %s", project_id, node_key, reply)
    return NodeResult(reply_text=reply, output_paths=[Path(artifact)])


def _tech_repair_changed(report: Mapping[str, Any]) -> bool:
    """Did the technical reconcile change project data?"""
    for key in ("добавлено_персонажей", "добавлено_предметов", "архивировано_предметов"):
        if report.get(key):
            return True
    for key in (
        "архивировано_персонажей",
        "затронуто_сцен_состав",
        "затронуто_сцен_предметы",
        "изменено_сцен_переназначением",
    ):
        if int(report.get(key) or 0):
            return True
    return bool(
        report.get("пространственный_план_изменён")
        or report.get("space_frames_изменён")
        or report.get("переназначено_кодов_предметов")
    )


async def _run_repair_integrity_apply_duplicate_cleanup(
    project: Any,
    *,
    node_key: str,
    integrity_report: Mapping[str, Any],
) -> NodeResult:
    """Удалить дубли-предметы по отчёту Integrity: реестр и все зависимые слои."""
    from app.db import SessionLocal
    from app.models import Project
    from app.services.plan_cinema import integrity_full_repair

    apply = _apply()
    project_id = int(project.id)
    duplicate_codes = integrity_full_repair.duplicate_item_codes(integrity_report)
    if not duplicate_codes:
        raise RuntimeError(f"#{project_id} {node_key}: в отчёте нет дублей-предметов")

    async with SessionLocal() as cleanup_session:
        cleanup_project = await cleanup_session.get(Project, project_id)
        if cleanup_project is None:
            raise RuntimeError(f"{node_key}: проект исчез перед удалением дублей")
        space_path = integrity_full_repair.space_artifact_path(cleanup_project)
        stats, space_content = await integrity_full_repair.apply_duplicate_item_cleanup(
            cleanup_session, cleanup_project, integrity_report
        )
        await cleanup_session.commit()
        integrity_full_repair.write_space_artifact(
            cleanup_project, space_content, path=space_path
        )

    async with SessionLocal() as check_session:
        fresh_project = await check_session.get(Project, project_id)
        if fresh_project is None:
            raise RuntimeError(f"{node_key}: проект исчез после удаления дублей")
        continuity_stats = await _apply_shot_continuity_repair(
            fresh_project, node_key=node_key
        )
        artifact = apply.save_artifact(
            fresh_project,
            node_key,
            ARTIFACT_INTEGRITY_REPAIR,
            {
                "источник": "Нода ремонта целостности",
                "схема": "plan_cinema_integrity_repair_v1",
                "режим": "удаление дублей предметов, уже описанных в карточках; плюс ремонт непрерывности шотов",
                "отчёт_целостности": str(
                    apply.artifact_path(
                        fresh_project,
                        _BY_KIND["integrity"].node_id,
                        ARTIFACT_INTEGRITY,
                    )
                ),
                "запрошенные_коды": duplicate_codes,
                "удалённые_коды": stats.get("удаленные_коды") or [],
                "статистика": stats,
                "непрерывность_шотов": continuity_stats,
                "проверка": {
                    "ok": True,
                    "область": "удаление дублей; остальные пункты отчёта не применялись; непрерывность шотов проверена и исправлена",
                },
                "LLM_часть_пересчитана": False,
                "пространство_обновлено": True,
            },
        )
        reply = (
            f"Ремонт целостности: удалено дублей-предметов "
            f"{stats.get('архивировано_предметов', 0)}; изменено сцен "
            f"{stats.get('изменено_сцен', 0)}; "
            f"шоты-непрерывность: патчей {continuity_stats.get('патчей', 0)}, "
            f"находок {continuity_stats.get('находок', 0)}; "
            f"остальные пункты отчёта не применялись; "
            f"отчёт {Path(artifact).name}"
        )
        logger.info("[#%s] %s: %s", project_id, node_key, reply)
        return NodeResult(reply_text=reply, output_paths=[Path(artifact)])


async def _run_repair_integrity_apply_additions(
    project: Any,
    *,
    node_key: str,
    integrity_report: Mapping[str, Any],
) -> NodeResult:
    """Ремонт нового формата: тех-сверка до манифеста и только добавления отчёта.

    Старый глубокий манифест содержит большой набор правок под прошлый
    сценарий. Для отчётов с ``техническая сверка`` он не применяется: сначала
    выравниваются коды и добавляются технически пропущенные записи, затем на
    свежих данных применяется только то, что перечислено в ``добавления``.
    """
    from app.db import SessionLocal
    from app.models import Project
    from app.services.plan_cinema import integrity_repair, integrity_tech
    from app.services.plan_cinema.patch_repair import (
        PatchError,
        apply_manifest,
        verify_manifest,
    )

    apply = _apply()
    project_id = int(project.id)

    async with SessionLocal() as tech_session:
        tech_project = await tech_session.get(Project, project_id)
        if tech_project is None:
            raise RuntimeError(f"{node_key}: проект исчез перед технической сверкой")
        tech_before = await integrity_tech.scan(tech_session, tech_project)
        try:
            tech_report = await integrity_tech.reconcile(tech_session, tech_project)
            await tech_session.commit()
        except Exception:
            await tech_session.rollback()
            raise

    manifest: dict[str, Any] = {"patches": []}
    patches: list[Any] = []
    report_ops = 0
    async with SessionLocal() as manifest_session:
        manifest_project = await manifest_session.get(Project, project_id)
        if manifest_project is None:
            raise RuntimeError(f"{node_key}: проект исчез перед применением добавлений")
        manifest = await integrity_repair.build_deep_repair_manifest(
            manifest_session,
            manifest_project,
            integrity_report,
            additions_only=True,
        )
        patches = manifest.get("patches") or []
        if not patches and not _tech_repair_changed(tech_report):
            raise RuntimeError(
                f"#{project_id} {node_key}: отчёт не содержит исправимых добавлений "
                "и технических расхождений; нода не будет молча писать пустой ремонт"
            )
        if patches:
            try:
                report = await apply_manifest(
                    manifest_session,
                    manifest_project,
                    manifest,
                    dry_run=False,
                )
                await manifest_session.commit()
            except (PatchError, ValueError, TypeError):
                await manifest_session.rollback()
                raise
            report_ops = report.operations
            async with SessionLocal() as check_session:
                fresh_project = await check_session.get(Project, project_id)
                if fresh_project is None:
                    raise RuntimeError(f"{node_key}: проект исчез после ремонта")
                verify_problems = await verify_manifest(
                    check_session, fresh_project, manifest
                )
                if verify_problems:
                    raise RuntimeError(
                        f"#{project_id} {node_key}: ремонт не подтверждён "
                        f"({len(verify_problems)} расхождений): "
                        + "; ".join(verify_problems[:8])
                    )

    async with SessionLocal() as check_session:
        fresh_project = await check_session.get(Project, project_id)
        if fresh_project is None:
            raise RuntimeError(f"{node_key}: проект исчез после ремонта")
        tech_after = await integrity_tech.scan(check_session, fresh_project)
        continuity_stats = await _apply_shot_continuity_repair(
            fresh_project, node_key=node_key
        )
        artifact = apply.save_artifact(
            fresh_project,
            node_key,
            ARTIFACT_INTEGRITY_REPAIR,
            {
                "источник": "Нода ремонта целостности",
                "схема": "plan_cinema_integrity_repair_v1",
                "режим": "только добавления текущего отчёта",
                "отчёт_целостности": str(
                    apply.artifact_path(
                        fresh_project,
                        _BY_KIND["integrity"].node_id,
                        ARTIFACT_INTEGRITY,
                    )
                ),
                "манифест": manifest,
                "патчей": len(patches),
                "операций": report_ops,
                "проверка": {"ok": True, "проблем": 0, "область": "манифест"},
                "непрерывность_шотов": continuity_stats,
                "техническая_сверка": {
                    "до": tech_before.get("counts") or {},
                    "исполнено": tech_report,
                    "после": tech_after.get("counts") or {},
                },
                "переназначение_кодов_предметов": (
                    tech_report.get("переназначено_кодов_предметов") or {}
                ),
                "остаток_целостности": {
                    "проблем": len(tech_after.get("problems") or []),
                    "коды": [
                        str(item.get("код") or "")
                        for item in (tech_after.get("problems") or [])
                        if isinstance(item, Mapping)
                    ],
                },
                "LLM_часть_пересчитана": False,
            },
        )
    code_map = tech_report.get("переназначено_кодов_предметов") or {}
    reply = (
        f"Ремонт целостности применён в режиме добавлений текущего отчёта: "
        f"патчей {len(patches)}, операций {report_ops}; "
        f"шоты-непрерывность: патчей {continuity_stats.get('патчей', 0)}, "
        f"находок {continuity_stats.get('находок', 0)}; "
        f"тех-сверка: кодов переназначено {len(code_map)}, "
        f"персонажей +{len(tech_report.get('добавлено_персонажей') or [])}, "
        f"предметов +{len(tech_report.get('добавлено_предметов') or [])}, "
        f"сцен-состав {tech_report.get('затронуто_сцен_состав', 0)}, "
        f"сцен-предметы {tech_report.get('затронуто_сцен_предметы', 0)}; "
        f"тех-остаток {len(tech_after.get('problems') or [])} "
        "— список в отчёте; новые записи ждут пересборки профильных нод; "
        "LLM-часть отчёта не пересчитывалась; "
        f"отчёт {Path(artifact).name}"
    )
    logger.info("[#%s] %s: %s", project_id, node_key, reply)
    return NodeResult(reply_text=reply, output_paths=[Path(artifact)])


async def _run_repair_integrity_apply_full(
    project: Any,
    *,
    node_key: str,
    integrity_report: Mapping[str, Any],
) -> NodeResult:
    """Полный ремонт отчёта: добавления, смысловые правки, Пространство, тех-сверка."""
    from app.db import SessionLocal
    from app.models import Project
    from app.services.plan_cinema import (
        integrity_full_repair,
        integrity_repair,
        integrity_tech,
    )
    from app.services.plan_cinema.patch_repair import (
        PatchError,
        apply_manifest,
        verify_manifest,
    )

    apply = _apply()
    project_id = int(project.id)

    async with SessionLocal() as tech_session:
        tech_project = await tech_session.get(Project, project_id)
        if tech_project is None:
            raise RuntimeError(f"{node_key}: проект исчез перед технической сверкой")
        tech_before = await integrity_tech.scan(tech_session, tech_project)

    manifest: dict[str, Any] = {"patches": []}
    patches: list[Any] = []
    report_ops = 0
    async with SessionLocal() as manifest_session:
        manifest_project = await manifest_session.get(Project, project_id)
        if manifest_project is None:
            raise RuntimeError(f"{node_key}: проект исчез перед применением добавлений")
        manifest = await integrity_repair.build_deep_repair_manifest(
            manifest_session,
            manifest_project,
            integrity_report,
            additions_only=True,
        )
        patches = manifest.get("patches") or []
        if patches:
            try:
                report = await apply_manifest(
                    manifest_session,
                    manifest_project,
                    manifest,
                    dry_run=False,
                )
                await manifest_session.commit()
            except (PatchError, ValueError, TypeError):
                await manifest_session.rollback()
                raise
            report_ops = report.operations
            async with SessionLocal() as check_session:
                fresh_project = await check_session.get(Project, project_id)
                if fresh_project is None:
                    raise RuntimeError(f"{node_key}: проект исчез после ремонта")
                verify_problems = await verify_manifest(
                    check_session, fresh_project, manifest
                )
                if verify_problems:
                    raise RuntimeError(
                        f"#{project_id} {node_key}: добавления не подтверждены "
                        f"({len(verify_problems)} расхождений): "
                        + "; ".join(verify_problems[:8])
                    )

    semantic_stats: dict[str, Any] = {}
    async with SessionLocal() as semantic_session:
        semantic_project = await semantic_session.get(Project, project_id)
        if semantic_project is None:
            raise RuntimeError(f"{node_key}: проект исчез перед смысловой правкой")
        space_path = integrity_full_repair.space_artifact_path(semantic_project)
        semantic_stats, space_content = await integrity_full_repair.apply_full_semantics(
            semantic_session, semantic_project, integrity_report
        )
        await semantic_session.commit()
        integrity_full_repair.write_space_artifact(
            semantic_project, space_content, path=space_path
        )

    async with SessionLocal() as tech_session:
        tech_project = await tech_session.get(Project, project_id)
        if tech_project is None:
            raise RuntimeError(f"{node_key}: проект исчез перед финальной тех-сверкой")
        tech_report = await integrity_tech.reconcile(tech_session, tech_project)
        await tech_session.commit()

    async with SessionLocal() as check_session:
        fresh_project = await check_session.get(Project, project_id)
        if fresh_project is None:
            raise RuntimeError(f"{node_key}: проект исчез после ремонта")
        tech_after = await integrity_tech.scan(check_session, fresh_project)
        continuity_stats = await _apply_shot_continuity_repair(
            fresh_project, node_key=node_key
        )
        artifact = apply.save_artifact(
            fresh_project,
            node_key,
            ARTIFACT_INTEGRITY_REPAIR,
            {
                "источник": "Нода ремонта целостности",
                "схема": "plan_cinema_integrity_repair_v1",
                "режим": "добавления и все смысловые исправления текущего отчёта",
                "отчёт_целостности": str(
                    apply.artifact_path(
                        fresh_project,
                        _BY_KIND["integrity"].node_id,
                        ARTIFACT_INTEGRITY,
                    )
                ),
                "манифест": manifest,
                "патчей": len(patches),
                "операций": report_ops,
                "смысловые_правки": semantic_stats,
                "непрерывность_шотов": continuity_stats,
                "проверка": {"ok": True, "проблем": 0, "область": "манифест и смысловой проход"},
                "техническая_сверка": {
                    "до": tech_before.get("counts") or {},
                    "исполнено": tech_report,
                    "после": tech_after.get("counts") or {},
                },
                "остаток_целостности": {
                    "проблем": len(tech_after.get("problems") or []),
                    "коды": [
                        str(item.get("код") or "")
                        for item in (tech_after.get("problems") or [])
                        if isinstance(item, Mapping)
                    ],
                },
                "LLM_часть_пересчитана": False,
                "пространство_обновлено": True,
            },
        )
        residual = len(tech_after.get("problems") or [])
        reply = (
            f"Ремонт целостности выполнен полностью по текущему отчёту: "
            f"патчей добавлений {len(patches)}, операций {report_ops}; "
            f"смысловой проход: сцен изменено {semantic_stats.get('изменено_сцен', 0)}, "
            f"карточек {semantic_stats.get('изменено_карточек', 0)}; "
            f"шоты-непрерывность: патчей {continuity_stats.get('патчей', 0)}, "
            f"находок {continuity_stats.get('находок', 0)}; "
            f"тех-сверка после: технических остатков {residual}; "
            f"LLM-часть отчёта не пересчитывалась; отчёт {Path(artifact).name}"
        )
        logger.info("[#%s] %s: %s", project_id, node_key, reply)
        return NodeResult(reply_text=reply, output_paths=[Path(artifact)])


def _audit_compact_shot(shot: Mapping[str, Any]) -> dict[str, Any]:
    return {key: shot.get(key) for key in _AUDIT_SHOT_FIELDS if key in shot}


def _audit_compact_shot_list(shots: Any) -> list[dict[str, Any]]:
    return [
        _audit_compact_shot(shot)
        for shot in (shots or [])
        if isinstance(shot, Mapping)
    ]


def _audit_compact_cards(cards: Any) -> list[dict[str, Any]]:
    """Карточки Пространства без длинных повторов для LLM-проверки."""
    out: list[dict[str, Any]] = []
    for card in cards or []:
        if not isinstance(card, Mapping):
            continue
        row: dict[str, Any] = {
            key: card.get(key)
            for key in ("id", "логика_порядок", "фон_код", "действие")
            if key in card
        }
        for side in ("до", "после"):
            section = card.get(side) or {}
            if not isinstance(section, Mapping):
                row[side] = {"персонажи": [], "предметы": []}
                continue
            row[side] = {
                "персонажи": [
                    {
                        key: char.get(key)
                        for key in ("код", "имя", "где", "поза", "держит", "виден")
                        if key in char
                    }
                    for char in (section.get("персонажи") or [])
                    if isinstance(char, Mapping)
                ],
                "предметы": [
                    {
                        key: item.get(key)
                        for key in ("код", "название", "где", "виден")
                        if key in item
                    }
                    for item in (section.get("предметы") or [])
                    if isinstance(item, Mapping)
                ],
            }
        out.append(row)
    return out


def _audit_compact_logic(logic: Mapping[str, Any], number: int) -> dict[str, Any]:
    """Только единицы текущей сцены: LLM не должен читать логику всех 31 сцены."""
    recs = logic.get("сцены") if isinstance(logic, Mapping) else None
    record: Any = None
    if isinstance(recs, list):
        record = next(
            (
                item
                for item in recs
                if isinstance(item, Mapping)
                and int(item.get("номер") or 0) == int(number)
            ),
            None,
        )
    elif isinstance(recs, Mapping):
        record = recs.get(str(number)) or recs.get(number)
    if not isinstance(record, Mapping):
        return {"сцены": []}
    units = [
        {
            key: unit.get(key)
            for key in ("порядок", "тип", "кто", "кто_код", "что_делает", "реплика")
            if key in unit
        }
        for unit in (record.get("единицы") or [])
        if isinstance(unit, Mapping)
    ]
    return {
        "сцены": [
            {
                "номер": number,
                "место": record.get("место"),
                "код_локации": record.get("код_локации"),
                "единицы": units,
            }
        ]
    }


def _audit_edge(frame: Any, first: bool) -> dict[str, Any]:
    attrs = getattr(frame, "attrs", None) or {}
    shots = _frames_of(frame)
    edge = (shots[0] if first else shots[-1]) if shots else None
    return {
        "сцена": _scene_dict(frame),
        "крайний_кадр": _audit_compact_shot(edge) if isinstance(edge, Mapping) else None,
        "состояние_на_стыке": attrs.get(
            "начальное_состояние" if first else "конечное_состояние"
        ),
    }


async def _audit_pass(
    session: Any, project: Any, *, node_key: str
) -> tuple[Path, list[dict[str, Any]], list[dict[str, Any]]]:
    """Один LLM-проход «Проверки Шотов» по Логике, Пространству и кадрам."""
    apply = _apply()
    from app.services.plan_cinema.shot_continuity import shot_continuity_problems

    scenes = await apply.load_scenes(session, project)
    if not scenes:
        raise RuntimeError(
            f"#{getattr(project, 'id', '?')} {node_key}: нет сцен — сначала «Сцены по плану»"
        )
    characters = await apply.load_characters(session, project)
    registry = _registry_list(characters)
    master = _read_master(project, node_key, _BY_KIND["audit"])
    vo_source = _vo().shots_node_vo_source(project, _BY_KIND["shots"].node_id)
    spatial_plan: Mapping[str, Any] = {}
    spatial_path = Path(project.data_dir) / "spatial-layout-v1.json"
    if spatial_path.is_file():
        try:
            spatial_plan = json.loads(spatial_path.read_text(encoding="utf-8")).get("plan") or {}
        except (OSError, ValueError):
            spatial_plan = {}
    # Атрибут пространства снесён прошлым полным перезапуском «Шотов»: берём
    # актуальные карточки из артефакта «Пространства», если атрибута нет.
    space_artifact: Mapping[str, Any] = {}
    space_path = (
        Path(project.data_dir) / "excel_gpt_uploads"
        / _BY_KIND["space"].node_id / "space_frames.json"
    )
    if space_path.is_file():
        try:
            space_artifact = json.loads(space_path.read_text(encoding="utf-8")).get("сцены") or {}
        except (OSError, ValueError):
            space_artifact = {}

    verdicts: list[dict[str, Any]] = []
    violations_total: list[dict[str, Any]] = []
    jobs: list[dict[str, Any]] = []
    for index, frame in enumerate(scenes):
        scene = _scene_dict(frame)
        number = int(scene["номер"])
        speech = _speech_of(frame)
        kadry = _frames_of(frame)
        attrs = getattr(frame, "attrs", None) or {}
        raw_logic = attrs.get("логика_сцены") or {}
        try:
            logic = shot_inputs.prepare_shots_logic(raw_logic, speech)
        except shot_inputs.ShotInputError:
            logic = raw_logic
        cards = attrs.get(shot_inputs.SPACE_ATTR)
        if not isinstance(cards, list) or not cards:
            entry = space_artifact.get(str(number)) or {}
            cards = entry.get("кадры") if isinstance(entry, Mapping) else entry
        binding = (spatial_plan.get("scenes") or {}).get(str(number)) or {}
        passport = (spatial_plan.get("locations") or {}).get(binding.get("location_id"))
        mechanic_violations = _shot_mechanics(
            kadry, vo_mode=vo_source is not None, scene=scene
        )
        continuity_violations = shot_continuity_problems(kadry, scene_number=number)
        neighbours = {
            "предыдущая": _audit_edge(scenes[index - 1], first=False) if index > 0 else None,
            "следующая": _audit_edge(scenes[index + 1], first=True)
            if index + 1 < len(scenes) else None,
        }
        prompt = _render(
            master,
            сцена=_json(scene),
            логика=_json(_audit_compact_logic(logic, number)),
            пространство=_json(_audit_compact_cards(cards)),
            кадры=_json(_audit_compact_shot_list(kadry)),
            речь=_json(speech),
            реестр_персонажи=_json(registry),
            паспорт=_json(passport),
            механические_нарушения=_json(mechanic_violations),
            соседи=_json(neighbours),
        )
        jobs.append(
            {
                "scene": scene,
                "prompt": prompt,
                "continuity": continuity_violations,
            }
        )

    async def _ask_scene(job: dict[str, Any]) -> dict[str, Any]:
        payload = await _ask_json(
            project, node_key, job["prompt"], "Отчёт проверки Шотов по логике, пространству и камере."
        )
        qc = payload.get("qc") if isinstance(payload, dict) else None
        if isinstance(qc, dict) and str(qc.get("verdict") or "") == "fail":
            violations = [
                row for row in (qc.get("violations") or []) if isinstance(row, dict)
            ]
            issues = qc.get("issues") or []
            if not violations and not issues:
                retry_prompt = (
                    job["prompt"]
                    + "\n\n## Исправь формат ответа\n\n"
                    "Предыдущий ответ: verdict=\"fail\", но violations и issues пусты — "
                    "это недопустимый отчёт. Верни JSON заново. Если нарушений нет — "
                    "verdict=\"pass\" с пустыми violations и issues. Если нарушения есть — "
                    "перечисли каждое отдельным объектом {code, shot, detail} и дай "
                    "соответствующий fix; для объективной невозможности проверки верни "
                    "issues и R-AUDIT-ISSUES."
                )
                logger.warning(
                    "[#%s] %s: сцена %s — LLM вернул fail без замечаний, повторяю запрос",
                    getattr(project, "id", "?"),
                    node_key,
                    job["scene"].get("номер"),
                )
                payload = await _ask_json(
                    project, node_key, retry_prompt,
                    "Исправленный отчёт проверки Шотов по логике, пространству и камере.",
                )
        return {**job, "payload": payload}

    async def _commit(answer: dict[str, Any]) -> None:
        scene, payload = answer["scene"], answer["payload"]
        qc = payload.get("qc")
        if not isinstance(qc, dict):
            raise RuntimeError(
                f"#{getattr(project, 'id', '?')} {node_key}: сцена {scene['номер']} — "
                "ответ без «qc»"
            )
        verdict = str(qc.get("verdict") or "")
        if verdict not in ("pass", "warn", "fail"):
            raise RuntimeError(
                f"#{getattr(project, 'id', '?')} {node_key}: сцена {scene['номер']} — "
                f"недопустимый verdict {verdict!r}"
            )
        violations = [row for row in qc.get("violations") or [] if isinstance(row, dict)]
        code_violations = [
            dict(row)
            for row in (answer.get("continuity") or [])
            if isinstance(row, dict)
        ]
        for row in code_violations:
            row["источник"] = "код"
        if code_violations:
            known = {
                (str(row.get("code") or ""), str(row.get("shot") or ""))
                for row in violations
            }
            for row in code_violations:
                signature = (str(row.get("code") or ""), str(row.get("shot") or ""))
                if signature not in known:
                    violations.append(row)
                    known.add(signature)
        issues = qc.get("issues") or []
        if code_violations:
            verdict = "fail"
        if verdict == "pass" and violations:
            verdict = "fail"
        if verdict == "fail" and not violations and not issues:
            raise RuntimeError(
                f"#{getattr(project, 'id', '?')} {node_key}: сцена {scene['номер']} — "
                "fail без violations/issues (LLM не объяснил вердикт)"
            )
        for row in violations:
            violations_total.append({"сцена": scene["номер"], **row})
        verdicts.append(
            {
                "номер": scene["номер"],
                "verdict": verdict,
                "violations": violations,
                "fixes": qc.get("fixes") or [],
                "issues": issues,
            }
        )

    size, stagger = _parallel_limits()
    logger.info(
        "[#%s] %s: проверка LLM сцен %s, пачка %s, пауза %.1f с",
        getattr(project, "id", "?"),
        node_key,
        len(jobs),
        size,
        stagger,
    )
    await _run_in_batches(
        jobs,
        _ask_scene,
        _commit,
        size=size,
        stagger=stagger,
        project_id=getattr(project, "id", "?"),
        node_key=node_key,
        label=lambda job: job["scene"]["номер"],
        rolling=True,
    )
    path = apply.save_artifact(
        project,
        node_key,
        ARTIFACT_AUDIT,
        {"сцены": verdicts, "источник": "LLM+код", "схема": "units"},
    )
    return Path(path), verdicts, violations_total


async def _run_report(session: Any, project: Any, *, node_key: str) -> NodeResult:
    """Шаг 9: HTML-отчёт сцен и кадров (код, без GPT).

    Свой шаблон группы: общий ``shots_report`` описывает старую цепочку с
    закадром, а здесь закадра нет вовсе — только план, сцены, речь, фоны и кадры.
    """
    from app.services.plan_cinema import report as plan_report

    apply = _apply()
    scenes = await apply.load_scenes(session, project)
    if not scenes:
        raise RuntimeError(f"#{getattr(project, 'id', '?')} {node_key}: нет сцен для отчёта")
    characters = await apply.load_characters(session, project)
    backgrounds = await apply.load_backgrounds(session, project)
    path = plan_report.write_report(
        project, scenes=scenes, characters=characters, backgrounds=backgrounds
    )
    shots_total = sum(len(_frames_of(frame)) for frame in scenes)
    path_artifact = apply.save_artifact(
        project,
        node_key,
        ARTIFACT_REPORT,
        {
            "отчёт": str(path),
            "сцен": len(scenes),
            "кадров": shots_total,
            "персонажей": len(characters),
            "фонов": len(backgrounds),
        },
    )
    return NodeResult(
        reply_text=f"отчёт: сцен {len(scenes)}, кадров {shots_total}, файл {path.name}",
        output_paths=[path, path_artifact],
    )


# ── Промты картинок: финальный промт кадра из переменных ────────────────────

#: Панели листа фона 2×2: номер → место на картинке.
SHEET_PANEL_PLACES: dict[int, str] = {
    1: "верхний левый",
    2: "верхний правый",
    3: "нижний левый",
    4: "нижний правый",
}
#: В листе всегда четыре панели (``backgrounds_render.SHEET_ANGLES_COUNT``).
SHEET_PANEL_COUNT = len(SHEET_PANEL_PLACES)
#: Ракурс кадра → ближайший ракурс панели (канон ``backgrounds_render.SHEET_ANGLE_EN``).
_ANGLE_NEAREST: dict[str, str] = {
    "фронт": "фронт",
    "3/4": "3/4",
    "с плеча": "3/4",
    "профиль": "3/4",
    "сзади": "фронт",
    "со спины": "фронт",
    "сверху": "фронт",
    "снизу": "фронт",
    "макро": "3/4",
}
#: Крупность по возрастанию: панель с ближайшей крупностью предпочтительнее.
_PLAN_RANK: tuple[str, ...] = (
    "ОБЩИЙ",
    "СРЕДНИЙ",
    "СРЕДНЕ-КРУПНЫЙ",
    "КРУПНЫЙ",
    "ДЕТАЛЬ",
    "МАКРО",
)
#: Поля кадра, которые уходят модели: старый промт не нужен, он пишется с нуля.
_PROMPT_INPUT_KEYS: tuple[str, ...] = (
    "id",
    "номер",
    "порядок",
    "план",
    "ракурс",
    "высота",
    "линза",
    "место",
    "действие",
    "кто_где",
    "позы",
    "эмоции",
    "предметы",
    "говорит",
    "реплика",
    "звук",
    "фон_код",
    "кто",
    "где",
    "фон",
)
#: Линза по умолчанию, если в кадре нет своего поля.
PROMPT_LENS_DEFAULT = "35"


def _angle_key(raw: Any) -> str:
    return " ".join(str(raw or "").split()).lower().replace("\\", "/")


def _plan_rank(raw: Any) -> int:
    text = " ".join(str(raw or "").split()).upper()
    for index, name in enumerate(_PLAN_RANK):
        if name in text:
            return index
    return 1


def _closest_panel(
    panels: Sequence[Mapping[str, Any]], shot: Mapping[str, Any]
) -> int:
    """Панель для кадра 5+: тот же ракурс, иначе ближайший по канону листа."""
    want = _angle_key(shot.get("ракурс"))
    if want:
        same = [
            (index, panel)
            for index, panel in enumerate(panels, 1)
            if _angle_key(panel.get("ракурс")) == want
        ]
        if same:
            rank = _plan_rank(shot.get("план"))
            return min(
                same,
                key=lambda item: (abs(_plan_rank(item[1].get("план")) - rank), item[0]),
            )[0]
        nearest = _ANGLE_NEAREST.get(want, "")
        if nearest:
            same = [
                (index, panel)
                for index, panel in enumerate(panels, 1)
                if _angle_key(panel.get("ракурс")) == nearest
            ]
            if same:
                return same[0][0]
    return 1


def _shot_panels(
    scenes: Sequence[Any], kadry_by_scene: Mapping[str, Sequence[Mapping[str, Any]]]
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, int]]:
    """(кадры-панели фона, номер панели каждого кадра).

    Панели листа — первые четыре кадра фона в порядке сцен (как их собирает
    ``_card_angles``). Кадры 5+ в лист не попадают: им достаётся панель по
    логике первых четырёх — тот же ракурс, при равенстве ближайшая крупность.
    """
    frames_by_bg: dict[str, list[dict[str, Any]]] = {}
    for frame in scenes:
        for shot in kadry_by_scene.get(str(getattr(frame, "uuid", ""))) or []:
            code = str(shot.get("фон_код") or "").strip()
            if not code:
                continue
            bucket = frames_by_bg.setdefault(code, [])
            if len(bucket) < SHEET_PANEL_COUNT:
                bucket.append(
                    {
                        "id": str(shot.get("id") or ""),
                        "ракурс": str(shot.get("ракурс") or ""),
                        "план": str(shot.get("план") or ""),
                    }
                )
    shot_panel: dict[str, int] = {}
    for bucket in frames_by_bg.values():
        for index, panel in enumerate(bucket, 1):
            if panel["id"]:
                shot_panel[panel["id"]] = index
    for frame in scenes:
        for shot in kadry_by_scene.get(str(getattr(frame, "uuid", ""))) or []:
            shot_id = str(shot.get("id") or "").strip()
            if not shot_id or shot_id in shot_panel:
                continue
            code = str(shot.get("фон_код") or "").strip()
            bucket = frames_by_bg.get(code) or []
            if bucket:
                shot_panel[shot_id] = _closest_panel(bucket, shot)
    return frames_by_bg, shot_panel


def _panels_payload(
    frames_by_bg: Mapping[str, Sequence[Mapping[str, Any]]],
    shot_panel: Mapping[str, int],
) -> dict[str, Any]:
    """Карта листа для промта: панели фонов, номер панели кадра, места на листе."""
    return {
        "фоны": {
            code: {
                str(index): str(panel.get("id") or "")
                for index, panel in enumerate(bucket, 1)
            }
            for code, bucket in frames_by_bg.items()
        },
        "кадры": {shot_id: panel for shot_id, panel in shot_panel.items()},
        "места": {str(number): place for number, place in SHEET_PANEL_PLACES.items()},
    }


def _ref_block(panel: int) -> str:
    """Служебный блок «Референсы» — дословно один и тот же в каждом промте."""
    place = SHEET_PANEL_PLACES.get(int(panel or 0), "")
    tail = f" ({place})" if place else ""
    return (
        "Референсы: каждый референс с персонажем — один персонаж, показанный с разных "
        "сторон. Лист фона — одна и та же локация в четырёх панелях; бери только "
        f"панель {panel}{tail}."
    )


def _prompt_input_card(card: Mapping[str, Any]) -> dict[str, Any]:
    return {key: card[key] for key in _PROMPT_INPUT_KEYS if key in card}


def _prompts_cards_problems(kadry_in: Sequence[Any], cards: Any) -> list[str]:
    """Что не так с карточками из ответа «Промтов картинок»."""
    if not isinstance(cards, list):
        return ["поле «кадры» — не список"]
    if len(cards) != len(kadry_in):
        return [f"кадров {len(cards)} вместо {len(kadry_in)}"]
    problems: list[str] = []
    for expected, got in zip(kadry_in, cards, strict=False):
        if not isinstance(got, dict):
            problems.append(f"кадр {expected.get('id')}: карточка не объект")
            continue
        shot_id = str(expected.get("id") or "")
        if str(got.get("id") or "") != shot_id:
            problems.append(f"кадр {shot_id}: id изменился на {got.get('id')!r}")
        text = " ".join(str(got.get("промт_картинки") or "").split())
        if not text:
            problems.append(f"кадр {shot_id}: пустой промт_картинки")
        elif len(text) < 200:
            problems.append(f"кадр {shot_id}: промт короче 200 символов ({len(text)})")
    return problems


def _style_tail_split(text: str, style_text: str) -> tuple[str, str]:
    """(тело, хвост стиля) — если промт уже кончается текстом стиля."""
    body = text.strip()
    style = " ".join(str(style_text or "").split())
    if style and body.endswith(style):
        return body[: -len(style)].strip(), style
    return body, ""


def _prompts_cards_merge(
    kadry_in: Sequence[Any],
    cards: Sequence[Any],
    shot_panel: Mapping[str, int],
    style_text: str,
) -> tuple[list[dict[str, Any]], int, list[str]]:
    """Карточки для записи: меняются только ``промт_картинки`` и ``панель_фона``.

    Код доводит промт до контракта: номер панели берёт из своей карты (модель
    могла не посчитать), блок «Референсы» вставляет дословно, стиль ставит
    последним блоком и режет тело под бюджет: тело ≤ 4000, стиль ≤ 700.
    """
    from app.services import frame_style

    style = " ".join(str(style_text or "").split())
    merged: list[dict[str, Any]] = []
    trimmed = 0
    defects: list[str] = []
    for original, got in zip(kadry_in, cards, strict=False):
        card = dict(original) if isinstance(original, dict) else {}
        shot_id = str(card.get("id") or "")
        panel = int(shot_panel.get(shot_id) or 0)
        text = " ".join(str((got or {}).get("промт_картинки") or "").split())
        body, tail = _style_tail_split(text, style)
        if not tail and style:
            # Стиля в ответе нет — код ставит его сам, последним блоком.
            body = text
        # Блок референсов обязателен и не режется: под него бронируем место,
        # обрезка идёт до него, а не по нему.
        ref = ""
        if panel and "Референс" not in body:
            ref = _ref_block(panel)
        budget = _CADR_BODY_MAX - (len(ref) + 1 if ref else 0)
        if len(body) > budget:
            body, cut = frame_style.trim_scene(body, budget)
            trimmed += int(cut)
        if ref:
            body = f"{body} {ref}".strip()
        final = f"{body}\n\n{style}".strip() if style else body
        if not final:
            defects.append(f"кадр {shot_id}: пустой промт после сборки")
        card["промт_картинки"] = final
        card["панель_фона"] = panel if panel else int(card.get("панель_фона") or 0)
        merged.append(card)
    return merged, trimmed, defects


async def _run_camera(session: Any, project: Any, *, node_key: str) -> NodeResult:
    from app.services.plan_cinema.camera_planning import run_camera

    return await run_camera(session, project, node_key=node_key)


async def _run_prompts_v2(session: Any, project: Any, *, node_key: str) -> NodeResult:
    from app.services.plan_cinema.assembled_prompt_node import run_prompts

    return await run_prompts(session, project, node_key=node_key)


_HANDLERS = {
    "intake": _run_intake,
    "dialogues_lf": _run_dialogues_lf,
    "cast_lf": _run_cast_lf,
    "items_lf": _run_items_lf,
    "locations_lf": _run_locations,
    "space_lf": _run_space,
    "shots_lf": _run_shots,
    "audit_lf": _run_audit,
    "logic_audit": _run_logic_audit,
    "audit": _run_audit_llm,
    "integrity": _run_integrity,
    "repair": _run_repair_integrity_apply,
    "scenes": _run_scenes,
    "cast": _run_cast,
    "items": _run_items,
    "skeleton": _run_skeleton,
    "dialogues": _run_dialogues,
    "locations": _run_locations,
    "light": _run_light,
    "logic": _run_logic,
    "space": _run_space,
    "shots": _run_shots,
    "camera": _run_camera,
    "backgrounds": _run_backgrounds,
    "qc": _run_qc,
    "fix": _run_fix,
    "check": _run_check,
    "style": _run_style,
    "report": _run_report,
    "prompts": _run_prompts_v2,
    "prompts_v2": _run_prompts_v2,
}



async def _finish_node(
    session: Any,
    project: Any,
    *,
    spec: PlanCinemaNodeSpec,
    node_key: str,
    slot_idx: int,
    result: NodeResult,
) -> None:
    """Отметить ноду завершённой так же, как это делают старые код-ноды."""
    from sqlalchemy.orm.attributes import flag_modified

    from app.services.gpt_operator import save_operator_result
    from app.services.node_jobs import project_meta_lock
    from app.services.run_sync import complete_excel_gpt_node_by_key

    # Две ноды одного проекта могут закончить одновременно: `meta` — один JSON
    # на проект, и чтение-правка-запись без секции теряет правки соседа
    # (список завершённых ключей, слоты, meta_patch). Секция короткая — только
    # слияние, сама работа ноды идёт вне её.
    async with project_meta_lock(int(getattr(project, "id", 0) or 0)):
        save_operator_result(
            project,
            node_key,
            input_paths=[],
            output_paths=result.output_paths,
            reply_text=result.reply_text,
            gate_status=result.gate_status,
        )
        # Свежий meta: соседняя нода могла успеть закоммитить свои ключи.
        try:
            await session.flush()
            await session.refresh(project)
        except Exception:  # noqa: BLE001 — без refresh сливаем то, что есть
            logger.debug("[#%s] %s: refresh meta перед слиянием не удался", getattr(project, "id", "?"), node_key)
        meta = dict(project.meta or {})
        done_keys = [str(key) for key in (meta.get("excel_gpt_completed_keys") or [])]
        if node_key not in done_keys:
            done_keys.append(node_key)
            meta["excel_gpt_completed_keys"] = done_keys
        completed = [int(x) for x in (meta.get("enrich_completed_slots") or []) if str(x).isdigit()]
        if slot_idx and slot_idx not in completed:
            completed.append(slot_idx)
            completed.sort()
            meta["enrich_completed_slots"] = completed
        # Снять метку можно только свою: у соседней ноды она обозначает её работу.
        if str(meta.get("active_excel_gpt_node_key") or "") == str(node_key):
            meta.pop("active_excel_gpt_node_key", None)
        if result.meta_patch:
            meta.update(result.meta_patch)
        project.meta = meta
        flag_modified(project, "meta")
        await session.flush()
    try:
        await complete_excel_gpt_node_by_key(
            session, project, node_key, enrich_slot=slot_idx
        )
    except Exception:  # noqa: BLE001
        logger.exception(
            "[#%s] %s: complete_excel_gpt_node_by_key failed",
            getattr(project, "id", "?"),
            node_key,
        )


async def run_plan_cinema_node(
    session: Any,
    project: Any,
    *,
    node_key: str,
    slot_idx: int,
) -> None:
    """Исполнить ноду группы ``plan_cinema`` по её ``node_key``.

    Хук раннера вызывает это после проверки ``is_plan_cinema_node``. Нода
    проверяет активацию (``meta.source_mode == "plan"``, нет смеси групп),
    диспетчеризует обработчик, отмечает завершение.
    """
    spec = plan_cinema_node_spec(node_key)
    if spec is None:
        raise RuntimeError(
            f"run_plan_cinema_node: {node_key!r} не нода группы {GROUP_ID}"
        )
    meta = dict(project.meta or {})
    assert_plan_cinema_activation(meta, node_key)
    handler = _HANDLERS[spec.kind]
    logger.info(
        "[#%s] plan_cinema %s (%s): старт",
        getattr(project, "id", "?"),
        node_key,
        spec.label,
    )
    from app.services.node_progress import finish_progress, node_progress_scope, track_node_progress
    from app.services.node_run_heartbeat import node_run_heartbeat

    scope = await node_progress_scope(session, project, node_key)
    with track_node_progress(project, node_key, scope=scope) as progress:
        async with node_run_heartbeat(int(getattr(project, "id", 0) or 0), node_key):
            result = await handler(session, project, node_key=node_key)
        await _finish_node(
            session,
            project,
            spec=spec,
            node_key=node_key,
            slot_idx=slot_idx,
            result=result,
        )
        finish_progress(progress)
    logger.info(
        "[#%s] plan_cinema %s: %s",
        getattr(project, "id", "?"),
        node_key,
        result.reply_text,
    )


__all__ = [
    "ARTIFACT_AUDIT",
    "ARTIFACT_CHECK",
    "ARTIFACT_DIALOGUES",
    "ARTIFACT_FIX",
    "ARTIFACT_PROMPTS",
    "ARTIFACT_QC",
    "ARTIFACT_REPORT",
    "ARTIFACT_SCENES",
    "ARTIFACT_SHOTS",
    "ARTIFACT_STYLE",
    "GROUP_ID",
    "LEGACY_SUFFIXES",
    "MIN_SCENES",
    "NODE_SPECS",
    "NodeResult",
    "PLAN_MODE",
    "PlanCinemaNodeSpec",
    "SOURCE_MODE_KEY",
    "assert_plan_cinema_activation",
    "is_plan_cinema_node",
    "mixed_group_conflict_error",
    "plan_cinema_node_ids",
    "plan_cinema_node_kind",
    "plan_cinema_node_spec",
    "plan_cinema_node_specs",
    "run_plan_cinema_node",
    "source_mode",
]
