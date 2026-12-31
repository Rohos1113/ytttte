"""Проверка сгенерированных картинок по нодам: локации, персонажи, фоны.

Одна кнопка «Проверка» на ноду. Механика одинаковая для всех трёх:

1. собираем единицы проверки (одна единица — одна карточка/лист);
2. режем на наборы так, чтобы вложений в запросе было не больше 8;
3. на каждый набор — ОДИН vision-вызов: правила агента из
   ``prompts/check_sheets/<scope>/default.md`` + данные единиц;
4. вердикты по ключам единиц кладём в ``project.meta["node_checks"][scope]``.

Данные единицы — ровно то, что ушло в генерацию: промт, карточка/паспорт,
условия видов. Картинки прикладываются как есть (без склейки в лист): модель
видит родное разрешение, а единицы различаются по номерам вложений.

Прогон идёт в фоне (``asyncio.Task``), статус читается из meta — HTTP не висит
на время vision-вызова.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from app.db import session_scope
from app.models import Artifact, ArtifactKind, Entity, Project

PROMPTS_ROOT = Path(__file__).resolve().parent.parent.parent / "prompts" / "check_sheets"
#: Ноды, для которых есть правила агента и сбор данных.
SCOPES = ("locations", "heroes", "items", "backgrounds", "frames")
SCOPE_TITLES = {
    "locations": "Локации",
    "heroes": "Персонажи",
    "items": "Предметы",
    "backgrounds": "Фоны",
    "frames": "Картинки",
}
META_KEY = "node_checks"
#: Куда в промте агента подставляются включённые механики.
MECHANICS_PLACEHOLDER = "{{MECHANICS}}"
#: Группы правил в промте ноды: заголовок и вводная фраза перед пунктами.
MECHANIC_GROUPS: dict[str, list[dict[str, str]]] = {
    "locations": [
        {"id": "check", "title": "ПРОВЕРЬ", "preamble": ""},
        {"id": "pair", "title": "СВЕРКА КАДРОВ МЕЖДУ СОБОЙ (кадр 1 vs кадр 2)", "preamble": "Это главная проверка карточки: смотри на кадры одновременно и сверяй их друг с другом, а не только с паспортом. Если кадров больше двух — сверяй все пары."},
    ],
    "heroes": [
        {"id": "check", "title": "ПРОВЕРЬ", "preamble": ""},
        {"id": "views", "title": "СВЕРКА РАКУРСОВ МЕЖДУ СОБОЙ (avatar vs фронт/3/4/профиль/спина)", "preamble": "Сравнивай виды листа друг с другом, а не только с описанием."},
    ],
    "items": [
        {"id": "check", "title": "ПРОВЕРЬ", "preamble": "Проверяй композицию по исходному промту: одиночный предмет не обязан иметь turnaround персонажа."},
    ],
    "backgrounds": [
        {"id": "check", "title": "ПРОВЕРЬ", "preamble": ""},
        {"id": "panels", "title": "СВЕРКА ПАНЕЛЕЙ МЕЖДУ СОБОЙ", "preamble": "Это главная проверка листа: сравнивай панели друг с другом, а не только с паспортом."},
    ],
    "frames": [
        {"id": "check", "title": "ПРОВЕРЬ", "preamble": ""},
        {"id": "scene", "title": "СВЕРКА КАДРОВ ОДНОЙ СЦЕНЫ МЕЖДУ СОБОЙ (обязательно)", "preamble": "Кадры в запросе — одна сцена, одна локация, одна мизансцена, снятая с разных точек. Сверяй их ДРУГ С ДРУГОМ, попарно, ищи рассинхрон обстановки и мест персонажей. Любое из перечисленного — fail с указанием пары: «кадр ... vs кадр ...: ...»."},
        {"id": "sheet", "title": "СВЕРКА КАДРА С ПАНЕЛЬЮ ЛИСТА", "preamble": "Сверяй кадр с той панелью листа фона, с которой он снят (панель и вид указаны в данных фона)."},
    ],
}

#: Механики проверки: каждая привязана к своей части промта (группа + правило).
#: Выключенная или «игнорируемая» механика вырезается из промта автоматически,
#: а правка текста правила уходит в промт вместо исходного текста.
MECHANICS: dict[str, list[dict[str, str]]] = {
    "locations": [
        {"id": "check_1", "group": "check", "title": "Текстуры и материалы", "rule": "Текстуры и материалы: стены, пол, потолок, ткань, металл, дерево, посуда — правдоподобные. Нет пластика, замыливания, повторов, «нарисованных» пятен и мыла."},
        {"id": "check_2", "group": "check", "title": "Предметы и обстановка", "rule": "Предметы и обстановка: всё, что перечислено в паспорте, есть, в нужном количестве и на своих местах. Нет мебели и объектов, которых в паспорте нет."},
        {"id": "check_3", "group": "check", "title": "Планировка", "rule": "Планировка: стены, дверь, окна, проёмы — там, где сказано в паспорте; ориентация (север сверху) не нарушена; пропорции помещения правдоподобны."},
        {"id": "check_4", "group": "check", "title": "Техбрак", "rule": "Техбрак: нет склеек, швов между кадрами, обрезанных объектов, читаемого текста, подписей, водяных знаков."},
        {"id": "pair_1", "group": "pair", "title": "Перекрытие «перед/за»", "rule": "Перекрытие «перед/за»: если в кадре 1 предмет ближе к камере и загораживает другой (стул перед столом, машина перед воротами, колонна перед дверью), то в кадре 2, снятом с другой стороны, он обязан уйти в глубину или оказаться за этим предметом. Один и тот же порядок перекрытия в обоих кадрах — fail."},
        {"id": "pair_2", "group": "pair", "title": "Обратная сторона объекта", "rule": "Обратная сторона объекта: если в кадре 1 объект показан одной стороной (кабина, лицевой борт, прилавок, лицевая сторона шкафа), в кадре 2 обязана быть видна противоположная (корма, обратный борт, задняя стенка, спинка), а не тот же бок ещё раз."},
        {"id": "pair_3", "group": "pair", "title": "Смежность стен, дверей, окон", "rule": "Смежность стен, дверей, окон: стена слева от двери в кадре 1 становится стеной справа в кадре 2; окна, двери, проёмы и мебель сохраняют места на плане; последовательность стен при обходе не меняется."},
        {"id": "pair_4", "group": "pair", "title": "Зеркальность", "rule": "Зеркальность: стороны не отражены. Асимметричное (надпись, разметка, одинокое окно, шкаф у стены) не перескакивает на другую сторону."},
        {"id": "pair_5", "group": "pair", "title": "Куда смотрит камера", "rule": "Куда смотрит камера: камеры стоят у противоположных концов и смотрят навстречу, разворот около 180°, высота и крупность сопоставимы. Два вида с одного конца — fail."},
        {"id": "pair_6", "group": "pair", "title": "Один набор", "rule": "Один набор: число и состав предметов одинаковы. Предмет, невидимый за камерой в кадре 1, появляется в кадре 2; ничего не исчезает и не дублируется."},
    ],
    "heroes": [
        {"id": "check_1", "group": "check", "title": "Соответствие промту и карточке", "rule": "Соответствие промту и карточке: пол, возраст, телосложение, лицо, причёска, одежда и обувь — те, что описаны. Другой персонаж или переодетый — fail."},
        {"id": "check_2", "group": "check", "title": "Руки", "rule": "Руки: пальцы не склеены, их по пять на каждой руке, нет лишних или недостающих пальцев, кистей, раздвоений и «плавников». Ноги и конечности — в правильном количестве."},
        {"id": "check_3", "group": "check", "title": "Артефакты и мусор", "rule": "Артефакты и мусор: нет скриншотов UI, заглушек, логотипов, читаемого текста, водяных знаков, посторонних предметов и персонажей, нет дублей одного и того же вида в листе."},
        {"id": "check_4", "group": "check", "title": "Лист собран по шаблону", "rule": "Лист собран по шаблону: крупный бюст сверху, ряд из четырёх фигур в полный рост (фронт, 3/4, профиль, спина), ряд из четырёх лиц крупно. Другая раскладка, полосы сбоку, нет ряда лиц — fail с указанием, чего нет."},
        {"id": "check_5", "group": "check", "title": "Качество", "rule": "Качество: чёткие черты, читаемые материалы (хлопок, холст, кожа), нет мыла, замыливания, пластика и грубых ошибок анатомии."},
        {"id": "views_1", "group": "views", "title": "Обратная сторона", "rule": "Обратная сторона: спина — это действительно спина (затылок, спина одежды, задник обуви), а не ещё раз лицо. Профиль и 3/4 — разные повороты, а не один и тот же вид."},
        {"id": "views_2", "group": "views", "title": "Стороны тела не зеркалятся", "rule": "Стороны тела не зеркалятся: родинка, шрам, пробор, серьга, ремень, карман, сумка, пятно на одежде остаются на той же стороне во всех ракурсах."},
        {"id": "views_3", "group": "views", "title": "Перекрытие «перед/за»", "rule": "Перекрытие «перед/за»: то, что спереди на фронте (воротник, застёжка, карман, подол), на спине видно как изнанку или заднюю часть, а не снова спереди; шарф, ремень, сумка не перескакивают через плечо на другую сторону."},
        {"id": "views_4", "group": "views", "title": "Один и тот же человек и одежда", "rule": "Один и тот же человек и одежда: лицо, возраст, рост, причёска, цвета и материалы совпадают между бюстом, фигурами и лицами. Лицо «плывёт» между ракурсами — fail."},
        {"id": "views_5", "group": "views", "title": "Анатомия в каждом ракурсе", "rule": "Анатомия в каждом ракурсе: стопы, кисти, колени и локти не перевёрнуты; в профиле правильная сторона лица."},
        {"id": "views_6", "group": "views", "title": "Масштаб и стойка", "rule": "Масштаб и стойка: рост одинаков, телосложение не меняется от вида к виду."},
    ],
    "items": [
        {"id": "check_1", "group": "check", "title": "Соответствие предмету", "rule": "Соответствие предмету: форма, цвет, материал, размеры, состояние и отличительные детали совпадают с описанием и промтом. Другой предмет — fail."},
        {"id": "check_2", "group": "check", "title": "Геометрия и материалы", "rule": "Геометрия и материалы: предмет цельный, детали соединены правдоподобно, нет лишних частей, сломанной перспективы, мыла и пластиковых текстур."},
        {"id": "check_3", "group": "check", "title": "Композиция по промту", "rule": "Композиция по промту: нужные ракурсы и количество предметов, предмет целиком виден, важные детали не обрезаны. Не требуй дополнительных видов, если их нет в промте."},
        {"id": "check_4", "group": "check", "title": "Артефакты и мусор", "rule": "Артефакты и мусор: нет посторонних людей, рук, лишних объектов, UI, водяных знаков и подписей, если они не предусмотрены промтом."},
    ],
    "backgrounds": [
        {"id": "check_1", "group": "check", "title": "Соответствие ракурса своим условиям", "rule": "Соответствие ракурса своим условиям: каждая панель показывает то, что описано в её виде — с той точки, с той высоты, в ту сторону и с той крупностью. Не тот ракурс в панели — fail с указанием панели и вида."},
        {"id": "check_2", "group": "check", "title": "Одна локация и референс", "rule": "Одна локация и референс: планировка, ориентация, стороны света, число и расположение построек, техники и мебели совпадают с карточкой локации."},
        {"id": "check_3", "group": "check", "title": "Ракурсы не перевёрнуты", "rule": "Ракурсы не перевёрнуты, не обрезаны, не склеены между собой, нет швов и «двойных» объектов на стыках, перспектива не сломана."},
        {"id": "check_4", "group": "check", "title": "Качество текстур и предметов", "rule": "Качество текстур и предметов: материалы правдоподобные, без мыла, пластика и повторов. Нет читаемого текста, подписей, водяных знаков."},
        {"id": "panels_1", "group": "panels", "title": "Перекрытие «перед/за»", "rule": "Перекрытие «перед/за»: что в одной панели ближе к камере и загораживает другое, в панели с другой точкой обязано уйти в глубину или оказаться за этим предметом. Один и тот же порядок перекрытия во всех панелях — fail."},
        {"id": "panels_2", "group": "panels", "title": "Обратная сторона объектов", "rule": "Обратная сторона объектов: в разных панелях видны разные стороны (грузовик — кабина/борт/корма, ворота — снаружи/изнутри, ангар — фасад/торец). Один и тот же бок во всех панелях — fail."},
        {"id": "panels_3", "group": "panels", "title": "Смежность", "rule": "Смежность: забор, ворота, постройки, окна, техника соседствуют одинаково; обход локации по кругу даёт одну и ту же последовательность."},
        {"id": "panels_4", "group": "panels", "title": "Что за камерой", "rule": "Что за камерой: объект за спиной камеры в одной панели обязан быть виден в панели с противоположным направлением; объект из глубины одной панели не пропадает в соседней, где он должен быть в кадре."},
        {"id": "panels_5", "group": "panels", "title": "Зеркальность", "rule": "Зеркальность: стороны света и асимметрия не отражены; север не перескакивает на другую сторону; надписи и разметка не зеркалятся."},
        {"id": "panels_6", "group": "panels", "title": "Один набор", "rule": "Один набор: число и состав предметов одинаковы во всех четырёх панелях; ничего не телепортируется, не дублируется и не выпадает из-за смены камеры."},
        {"id": "panels_7", "group": "panels", "title": "Направления камер согласованы с условиями видов", "rule": "Направления камер согласованы с условиями видов: панели смотрят в разные стороны, а не в одну, и не повторяют одну точку."},
    ],
    "frames": [
        {"id": "check_1", "group": "check", "title": "Кадр соответствует промту", "rule": "Кадр соответствует промту: план и камера (фокусное, ракурс, высота), мизансцена и места персонажей, действие, что в кадре есть и чего быть не должно. Расхождение с промтом — fail."},
        {"id": "check_2", "group": "check", "title": "Фон взят нужный из сетки", "rule": "Фон взят нужный из сетки: кадр показывает именно тот лист и тот ракурс/панель, что указаны в промте и в данных фона."},
        {"id": "check_3", "group": "check", "title": "Фон согласован с канонической карточкой локации", "rule": "Фон согласован с канонической карточкой локации: стены, проёмы, двери, окна, мебель, планировка — там, где на референсе локации."},
        {"id": "check_4", "group": "check", "title": "Персонажи совпадают с прикреплёнными реф-листами и карточками", "rule": "Персонажи совпадают с прикреплёнными реф-листами и карточками: лица, причёски, одежда, возраст, приметы. Перепутанные персонажи, чужой человек или лишние люди — fail."},
        {"id": "check_5", "group": "check", "title": "Руки и анатомия", "rule": "Руки и анатомия: пальцы не склеены, их по пять на каждой руке, нет лишних конечностей, раздвоений, «плавников»."},
        {"id": "check_6", "group": "check", "title": "Артефакты и мусор", "rule": "Артефакты и мусор: нет скриншотов, заглушек, читаемого текста, водяных знаков, случайных предметов; нет сетки, коллажа, кадра-исходного фона вместо нового кадра."},
        {"id": "check_7", "group": "check", "title": "Композиция и качество", "rule": "Композиция и качество: главные объекты читаются, важные части не обрезаны, кадр не размыт, нет мыла и грубого пластика."},
        {"id": "scene_1", "group": "scene", "title": "Мебель и предметы не переезжают", "rule": "Мебель и предметы не переезжают: то, что в одном кадре стоит слева от персонажа, в другом не может оказаться справа от него; стол, шкаф, печь, окна и двери сохраняют своё место относительно фигур и камеры."},
        {"id": "scene_2", "group": "scene", "title": "Стороны света и экранные стороны совпадают", "rule": "Стороны света и экранные стороны совпадают: персонаж, стоящий в одном кадре слева, в другом не оказывается справа от того же человека, если камера осталась по ту же сторону мизансцены."},
        {"id": "scene_3", "group": "scene", "title": "Порядок «ближе/дальше» устойчив", "rule": "Порядок «ближе/дальше» устойчив: кто был ближе к камере и кто загораживал кого, не меняется между кадрами без смены точки съёмки; персонаж, стоявший за спиной другого, не выходит вперёд."},
        {"id": "scene_4", "group": "scene", "title": "Состав в кадре соответствует промту каждого кадра", "rule": "Состав в кадре соответствует промту каждого кадра: лишний человек, которого в промте нет, или пропавший — fail; частично видимые фигуры показаны ровно теми частями, что записаны."},
        {"id": "scene_5", "group": "scene", "title": "Одна и та же одежда", "rule": "Одна и та же одежда, причёска и возраст персонажа во всех кадрах сцены; перепутанные роли (отец вместо сына, мать вместо отца) — fail."},
        {"id": "scene_6", "group": "scene", "title": "Крупность и направление камеры у каждого кадра свои по промту", "rule": "Крупность и направление камеры у каждого кадра свои по промту, но пространство вокруг фигур остаётся одним и тем же помещением: не должно быть двух разных комнат, разной расстановки или разного числа окон."},
        {"id": "sheet_1", "group": "sheet", "title": "Перекрытие «перед/за»", "rule": "Перекрытие «перед/за»: порядок предметов от камеры совпадает с панелью — что в панели ближе и загораживает другое, то и в кадре ближе; предмет, ушедший в глубину в панели, не оказался на переднем плане в кадре."},
        {"id": "sheet_2", "group": "sheet", "title": "Обратная сторона объекта", "rule": "Обратная сторона объекта: если панель показывает объект одной стороной, кадр обязан показывать ту же сторону; другой борт, корма или изнанка вместо нужного — fail."},
        {"id": "sheet_3", "group": "sheet", "title": "За камерой ничего не дорисовывается", "rule": "За камерой ничего не дорисовывается: объект, который в панели за спиной камеры, не появляется в кадре; объект из кадра панели не пропадает."},
        {"id": "sheet_4", "group": "sheet", "title": "Смежность и зеркальность", "rule": "Смежность и зеркальность: стены, двери, окна и мебель стоят с той же стороны, что в панели; кадр не отзеркален — надписи, разметка, асимметрия на своих местах."},
        {"id": "sheet_5", "group": "sheet", "title": "Куда смотрит камера", "rule": "Куда смотрит камера: направление, высота и крупность те же, что в панели вида; сдвиг на другой ракурс — fail."},
        {"id": "sheet_6", "group": "sheet", "title": "Масштаб и свет", "rule": "Масштаб и свет: размеры предметов и направление света согласованы с панелью, персонажи не «вклеены» уменьшенными или увеличенными."},
    ],
}

MODES = ("notify", "auto")
#: Настройки проверки по умолчанию. Живут в ``meta["node_checks"][scope]["settings"]``.
SETTINGS_DEFAULTS: dict[str, Any] = {
    "mode": "notify",
    "auto_check": False,
    "max_cycles": 2,
    "agent": "default",
    #: id механики → включена ли. Пусто = включены все.
    "mechanics": {},
    #: id механики → реакция на ошибку: critical | attention | ignore.
    "severity": {},
    "thresholds": {},
    "best_variant_mode": "confirm",
    #: id механики → отредактированный владельцем текст правила.
    "rule_texts": {},
    #: Свои правила, добавленные владельцем: [{id,title,rule,severity}].
    "custom_mechanics": [],
}
#: Три варианта реагирования на ошибку: красное / жёлтое / белое.
SEVERITIES = ("critical", "attention", "ignore")
SEVERITY_TITLES = {
    "critical": "критическая ошибка",
    "attention": "требует внимания",
    "ignore": "игнорировать",
}
#: Потолок циклов: вводится вручную в UI, больше пяти — это уже долго и дорого.
MIN_CYCLES = 1
MAX_CYCLES = 5
#: Сколько вердиктов хранить в истории одной единицы.
HISTORY_LIMIT = 12
#: Потолок текста одного правила механики (правится руками в UI).
MAX_RULE_CHARS = 2000
#: Сколько своих правил владелец может добавить ноде.
MAX_CUSTOM_MECHANICS = 20
#: Разбивка на запросы: не больше 8 картинок и 24k символов текста на один вызов.
MAX_IMAGES = 8
MAX_TEXT_PER_REQUEST = 24_000
#: Потолок текста одной единицы в промте (промт кадра бывает длинным).
UNIT_TEXT_LIMIT = 1_500
#: Таймауты запросов к модели: проверка одной картинки и обычный вызов.
PREFERRED_TIMEOUT_S = 120
VISION_TIMEOUT_S = 180


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


# ---------------------------------------------------------------- настройки


def normalize_settings(raw: Any = None, *, base: dict[str, Any] | None = None) -> dict[str, Any]:
    """Привести настройки к известному виду: дефолты, допустимые значения, границы.

    Ёмкость поля ``settings`` пишут и UI, и API, и старые проекты: мусор в meta
    не должен ронять проверку, поэтому неизвестное молча уходит в notify/max_cycles=2.
    """
    merged = dict(SETTINGS_DEFAULTS)
    if isinstance(base, dict):
        merged.update(base)
    patch = _as_dict(raw) if raw is not None else {}
    for key in ("mechanics", "severity", "thresholds", "rule_texts"):
        if isinstance(patch.get(key), dict):
            patch = {**patch, key: {**_as_dict(merged.get(key)), **patch[key]}}
    merged.update(patch)

    mode = str(merged.get("mode") or "").strip().lower()
    if mode not in MODES:
        mode = str(SETTINGS_DEFAULTS["mode"])

    raw_cycles = merged.get("max_cycles")
    try:
        cycles = int(raw_cycles) if raw_cycles is not None else int(SETTINGS_DEFAULTS["max_cycles"])
    except (TypeError, ValueError):
        cycles = int(SETTINGS_DEFAULTS["max_cycles"])
    cycles = max(MIN_CYCLES, min(MAX_CYCLES, cycles))

    auto_check = merged.get("auto_check")
    if isinstance(auto_check, str):
        auto_check = auto_check.strip().lower() in {"1", "true", "yes", "on", "да"}

    agent = str(merged.get("agent") or "").strip() or str(SETTINGS_DEFAULTS["agent"])
    return {
        "mode": mode,
        "auto_check": bool(auto_check),
        "max_cycles": cycles,
        "agent": agent,
        "mechanics": _clean_mechanics(raw=merged.get("mechanics")),
        "severity": _clean_severity(raw=merged.get("severity")),
        "thresholds": _clean_thresholds(merged.get("thresholds")),
        "best_variant_mode": merged.get("best_variant_mode") if merged.get("best_variant_mode") in {"auto", "confirm"} else "confirm",
        "rule_texts": _clean_rule_texts(raw=merged.get("rule_texts")),
        "custom_mechanics": _clean_custom_mechanics(raw=merged.get("custom_mechanics")),
    }


def _clean_thresholds(raw: Any) -> dict[str, float]:
    import math

    return {str(key): float(value) for key, value in (raw.items() if isinstance(raw, dict) else [])
            if isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and 0 <= value <= 100}


def _clean_severity(raw: Any) -> dict[str, str]:
    """Реакция на ошибку по каждой механике: только три известных значения."""
    out: dict[str, str] = {}
    if not isinstance(raw, dict):
        return out
    for key, value in raw.items():
        name = str(key or "").strip()
        level = str(value or "").strip().lower()
        if name and level in SEVERITIES:
            out[name] = level
    return out


def _clean_rule_texts(raw: Any) -> dict[str, str]:
    """Отредактированные тексты правил: обрезаем до разумной длины."""
    out: dict[str, str] = {}
    if not isinstance(raw, dict):
        return out
    for key, value in raw.items():
        name = str(key or "").strip()
        text = str(value or "").strip()
        if name and text:
            out[name] = text[:MAX_RULE_CHARS]
    return out


CUSTOM_ID_RE = re.compile(r"^custom_[a-z0-9_]{1,40}$")


def _clean_custom_mechanics(raw: Any) -> list[dict[str, Any]]:
    """Свои правила владельца: id, заголовок, текст и реакция. Мусор отбрасываем."""
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    used: set[str] = set()
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:120]
        rule = str(item.get("rule") or "").strip()[:MAX_RULE_CHARS]
        if not title or not rule:
            continue
        raw_id = str(item.get("id") or "").strip().lower()
        mech_id = raw_id if CUSTOM_ID_RE.match(raw_id) and raw_id not in used else f"custom_{index}"
        while mech_id in used:
            mech_id = f"{mech_id}_x"
        severity = str(item.get("severity") or "critical").strip().lower()
        if severity not in SEVERITIES:
            severity = "critical"
        used.add(mech_id)
        out.append({"id": mech_id, "title": title, "rule": rule, "severity": severity,
                    "threshold": _clean_thresholds({"value": item.get("threshold", 80)}).get("value", 80)})
        if len(out) >= MAX_CUSTOM_MECHANICS:
            break
    return out


def _clean_mechanics(raw: Any) -> dict[str, bool]:
    """Только известные id механик и только bool; мусор из старых meta отбрасываем."""
    out: dict[str, bool] = {}
    if not isinstance(raw, dict):
        return out
    for key, value in raw.items():
        name = str(key or "").strip()
        if not name:
            continue
        if isinstance(value, str):
            value = value.strip().lower() in {"1", "true", "yes", "on", "да"}
        out[name] = bool(value)
    return out


def _rules_by_id(scope: str, settings: dict[str, Any] | None) -> dict[str, str]:
    """Итоговый текст правила: своя правка владельца → своё правило → исходное."""
    settings = settings or {}
    rules = {item["id"]: item["rule"] for item in MECHANICS.get(scope, [])}
    for mech in _clean_custom_mechanics(settings.get("custom_mechanics")):
        rules[mech["id"]] = mech["rule"]
    rules.update(_clean_rule_texts(settings.get("rule_texts")))
    return rules


def mechanics_for(scope: str, settings: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Механики ноды: кусок промта, реальный текст правила и реакция на ошибку."""
    settings = settings or {}
    off_map = _clean_mechanics(settings.get("mechanics"))
    severity_map = _clean_severity(settings.get("severity"))
    thresholds = _clean_thresholds(settings.get("thresholds"))
    rule_map = _rules_by_id(scope, settings)
    custom = _clean_custom_mechanics(settings.get("custom_mechanics"))
    group_titles = {g["id"]: g["title"] for g in MECHANIC_GROUPS.get(scope, [])}

    out: list[dict[str, Any]] = []
    for item in MECHANICS.get(scope, []):
        severity = severity_map.get(item["id"], "critical")
        out.append(
            {
                "id": item["id"],
                "group": item["group"],
                "group_title": group_titles.get(item["group"], ""),
                "title": item["title"],
                "rule": rule_map.get(item["id"], item["rule"]),
                "threshold": thresholds.get(item["id"], item.get("threshold", 80)),
                "severity": severity,
                "severity_title": SEVERITY_TITLES[severity],
                "enabled": off_map.get(item["id"], True) and severity != "ignore",
                "edited": item["id"] in _clean_rule_texts(settings.get("rule_texts")),
                "custom": False,
            }
        )
    for item in custom:
        severity = severity_map.get(item["id"], item["severity"])
        out.append(
            {
                "id": item["id"],
                "group": "custom",
                "group_title": "Свои правила",
                "title": item["title"],
                "rule": rule_map.get(item["id"], item["rule"]),
                "threshold": thresholds.get(item["id"], item.get("threshold", 80)),
                "severity": severity,
                "severity_title": SEVERITY_TITLES[severity],
                "enabled": off_map.get(item["id"], True) and severity != "ignore",
                "edited": item["rule"] != rule_map.get(item["id"], item["rule"]),
                "custom": True,
            }
        )
    return out


def mechanics_block(scope: str, settings: dict[str, Any] | None = None) -> str:
    """Собрать кусок промта из включённых механик: выключенные просто исчезают."""
    items = [item for item in mechanics_for(scope, settings) if item["enabled"]]
    groups = MECHANIC_GROUPS.get(scope, [])
    if not items:
        return "Нет включённых правил: верни verdict=pass с пустым problems."

    attention = [item for item in items if item["severity"] == "attention"]
    lines: list[str] = []
    for group in groups:
        chunk = [item for item in items if item["group"] == group["id"]]
        if not chunk:
            continue
        if lines:
            lines.append("")
        lines.append(group["title"])
        if group["preamble"]:
            lines.append(group["preamble"])
        for number, item in enumerate(chunk, start=1):
            mark = "внимание: " if item["severity"] == "attention" else ""
            rule = item["rule"]
            lead = "" if rule.lower().startswith(item["title"].lower()) else f"{item['title']}. "
            lines.append(f"{number}. [{item['id']}; threshold={item['threshold']}] {mark}{lead}{rule}")

    custom = [item for item in items if item["group"] == "custom"]
    if custom:
        if lines:
            lines.append("")
        lines.append("СВОИ ПРАВИЛА ВЛАДЕЛЬЦА")
        for number, item in enumerate(custom, start=1):
            mark = "внимание: " if item["severity"] == "attention" else ""
            rule = item["rule"]
            lead = "" if rule.lower().startswith(item["title"].lower()) else f"{item['title']}. "
            lines.append(f"{number}. [{item['id']}; threshold={item['threshold']}] {mark}{lead}{rule}")

    lines.append("")
    lines.append("ОЦЕНКИ: верни mechanic_scores для КАЖДОГО включённого id: {id, score: число 0..100, reason: строка}. "
                 "100 = полностью соответствует. verdict=fail если хоть одна score < threshold; иначе pass. "
                 "score_percent = среднее mechanic_scores, score = score_percent / 100. Оценка обязательна даже при отсутствии дефектов.")
    if attention:
        lines.append("Для пунктов с прежней пометкой «внимание» также действуют числовые thresholds.")
    return "\n".join(lines)


def apply_mechanics(prompt: str, scope: str, settings: dict[str, Any] | None = None) -> str:
    """Подставить собранные механики в плейсхолдер промта; старые промты без него — дописать."""
    block = mechanics_block(scope, settings)
    if MECHANICS_PLACEHOLDER in prompt:
        return prompt.replace(MECHANICS_PLACEHOLDER, block)
    return prompt.rstrip() + "\n\n" + block + "\n"


def get_settings(project: Project, scope: str) -> dict[str, Any]:
    """Настройки проверки ноды из ``project.meta["node_checks"][scope]["settings"]``."""
    meta = project.meta if isinstance(project.meta, dict) else {}
    raw_checks = meta.get(META_KEY)
    checks: dict[str, Any] = raw_checks if isinstance(raw_checks, dict) else {}
    raw_state = checks.get(scope)
    state: dict[str, Any] = raw_state if isinstance(raw_state, dict) else {}
    return normalize_settings(state.get("settings"))


def write_settings(project: Project, scope: str, patch: dict[str, Any]) -> dict[str, Any]:
    """Слить правку настроек в meta и вернуть итог (валидация — в normalize_settings)."""
    clean = normalize_settings(patch, base=get_settings(project, scope))
    # Переключатели, реакции и тексты правил знает только своя нода: чужие id не тащим.
    # Свои правила владельца — тоже её id, их не выбрасываем.
    known = {item["id"] for item in MECHANICS.get(scope, [])} | {
        item["id"] for item in clean.get("custom_mechanics", [])
    }
    if known:
        clean["mechanics"] = {k: v for k, v in clean.get("mechanics", {}).items() if k in known}
        clean["severity"] = {k: v for k, v in clean.get("severity", {}).items() if k in known}
        clean["thresholds"] = {k: v for k, v in clean.get("thresholds", {}).items() if k in known}
        clean["rule_texts"] = {k: v for k, v in clean.get("rule_texts", {}).items() if k in known}
    meta = dict(project.meta or {})
    checks = dict(meta.get(META_KEY) or {})
    state = dict(checks.get(scope) or {})
    state["settings"] = clean
    checks[scope] = state
    meta[META_KEY] = checks
    project.meta = meta
    flag_modified(project, "meta")
    return clean


# ------------------------------------------------------------------ единицы


@dataclass
class Unit:
    """Одна проверяемая единица: ключ, данные, картинки."""

    key: str
    title: str
    prompt: str = ""
    card: str = ""
    #: Вложения по порядку. Первое — то, что проверяем, остальные — референсы.
    images: list[Path] = field(default_factory=list)
    #: Подписи вложений («лист фона», «референс локации»).
    image_roles: list[str] = field(default_factory=list)
    missing: bool = False

    @property
    def image_count(self) -> int:
        return max(1, len(self.images))


def _clip(text: Any, limit: int = UNIT_TEXT_LIMIT) -> str:
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    return value[:limit].rstrip() + "\n[…сокращено]"


def _as_dict(raw: Any) -> dict[str, Any]:
    """JSON-поле ORM: в ORM колонка приходит уже словарём, в сыром виде — строкой."""
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _attrs(entity: Entity | None) -> dict[str, Any]:
    return _as_dict(entity.attrs) if entity is not None else {}


def _is_live(attrs: dict[str, Any]) -> bool:
    return not (attrs.get("archived") or attrs.get("inactive"))


def _resolve_path(project: Project, raw: Any) -> Path | None:
    """Путь артефакта: абсолютный как есть, относительный — от папки проекта."""
    text = str(raw or "").strip()
    if not text:
        return None
    path = Path(text)
    candidates: list[Path] = [path]
    if not path.is_absolute():
        base = Path(project.data_dir)
        candidates = [base / text, base / "backgrounds" / text, base / "characters" / text, base / "items" / text,
                      base / "backgrounds" / "topdown" / text, path]
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def _artifact_meta(art: Artifact) -> dict[str, Any]:
    return _as_dict(art.meta) if art is not None else {}


def _latest_by(items: list[Artifact], key) -> dict[str, Artifact]:
    """Свежий артефакт на каждую группу (id растёт = новее)."""
    out: dict[str, Artifact] = {}
    for art in sorted(items, key=lambda a: a.id):
        code = key(art)
        if code:
            out[str(code)] = art
    return out


async def _artifacts(session, project: Project, kind: str) -> list[Artifact]:
    rows = await session.execute(
        select(Artifact).where(Artifact.project_id == project.id, Artifact.kind == kind)
    )
    return list(rows.scalars().all())


async def _entities(session, project: Project, etype: str) -> list[Entity]:
    rows = await session.execute(
        select(Entity).where(Entity.project_id == project.id, Entity.type == etype).order_by(Entity.code)
    )
    return list(rows.scalars().all())


def _views_text(attrs: dict[str, Any]) -> str:
    """Условия видов: ракурс, камера, высота, направление, крупность, состояние."""
    views = attrs.get("виды") or []
    if not isinstance(views, list):
        return ""
    lines: list[str] = []
    for view in views:
        if not isinstance(view, dict):
            continue
        vid = str(view.get("id") or view.get("view_id") or "?")
        parts = [f"- {vid}"]
        for label, keys in (
            ("название", ("название", "name", "title")),
            ("камера", ("камера", "camera")),
            ("высота", ("высота", "height")),
            ("направление", ("направление", "direction")),
            ("крупность", ("крупность", "scale")),
            ("состояние", ("состояние", "state")),
        ):
            value = next((view.get(k) for k in keys if view.get(k)), None)
            if isinstance(value, dict):
                value = ", ".join(f"{k}: {v}" for k, v in value.items() if v)
            if value:
                parts.append(f"{label}: {value}")
        lines.append("; ".join(parts))
    return "\n".join(lines)


# ---------------------------------------------------- сбор данных по нодам


async def collect_locations(session, project: Project) -> list[Unit]:
    """Канонические карточки локаций (v2): паспорт + промт локации."""
    entities = [e for e in await _entities(session, project, "background") if _attrs(e).get("background_plan_version") == 2]
    arts = await _artifacts(session, project, "location_reference")
    by_code = _latest_by(
        [a for a in arts if not _artifact_meta(a).get("archived")],
        lambda a: _artifact_meta(a).get("location_code"),
    )
    overrides = ((project.meta or {}).get("location_card_overrides") or {}) if isinstance(project.meta, dict) else {}
    units: list[Unit] = []
    # The location node also supports cards created locally in the UI. They do
    # not have an Entity row, but they are real generated images and must enter
    # the same vision-check pipeline as passport-backed locations.
    local_cards = ((project.meta or {}).get("location_local_cards") or {}) if isinstance(project.meta, dict) else {}
    local_codes = {str(code).strip() for code in local_cards if str(code).strip()}
    cards: list[tuple[str, dict[str, Any], Entity | None]] = []
    for entity_row in entities:
        attrs = _attrs(entity_row)
        if _is_live(attrs):
            cards.append((str(entity_row.code), attrs, entity_row))
    for code, raw in (local_cards.items() if isinstance(local_cards, dict) else ()):
        if code not in local_codes or not isinstance(raw, dict):
            continue
        cards.append((code, {
            "место": raw.get("name") or code,
            "описание": raw.get("description") or "",
            "промт": raw.get("prompt") or "",
        }, None))

    # The local Locations renderer also reads spatial passports before any
    # background Entity exists. Use its registry so every gallery card is checked.
    from app.services.plan_cinema.locations_render import load_locations

    known_codes = {code for code, _attrs_value, _entity in cards}
    for code, attrs in (await load_locations(session, project)).items():
        if code not in known_codes and _is_live(attrs):
            cards.append((code, attrs, None))

    seen: set[str] = set()
    for code, attrs, entity in sorted(cards, key=lambda item: item[0]):
        if code in seen:
            continue
        seen.add(code)
        art = by_code.get(code)
        image = _resolve_path(project, art.path) if art is not None else None
        meta = _artifact_meta(art) if art is not None else {}
        override = overrides.get(code) if isinstance(overrides, dict) else None
        if isinstance(override, dict) and str(override.get("prompt") or "").strip():
            prompt = f"[ручной оверрайд] {override['prompt']}"
        else:
            prompt = str(meta.get("prompt") or attrs.get("промт") or "")
        name = attrs.get("место") or (entity.name if entity is not None else None) or code
        card_parts = [f"МЕСТО: {name}"]
        if attrs.get("описание"):
            card_parts.append(f"ПАСПОРТ (что и где должно находиться): {_clip(attrs['описание'], 3200)}")
        views = _views_text(attrs)
        if views:
            card_parts.append(f"УСЛОВИЯ ВИДОВ:\n{_clip(views, 1800)}")
        units.append(
            Unit(
                key=f"loc:{code}",
                title=f"{code} — {name}".strip(" —"),
                prompt=_clip(prompt, 1200),
                card="\n".join(card_parts),
                images=[image] if image else [],
                image_roles=["каноническая карточка локации"],
                missing=image is None,
            )
        )
    return units


async def collect_heroes(session, project: Project) -> list[Unit]:
    """Листы персонажей: промт листа + карточка персонажа."""
    entities = [e for e in await _entities(session, project, "character") if _is_live(_attrs(e))]
    arts = await _artifacts(session, project, "hero_reference")
    by_code = _latest_by(
        arts,
        lambda a: _artifact_meta(a).get("excel_id") or Path(str(a.path or "")).stem,
    )
    units: list[Unit] = []
    for entity in entities:
        attrs = _attrs(entity)
        art = by_code.get(entity.code) if entity.code is not None else None
        image = _resolve_path(project, art.path) if art is not None else None
        meta = _artifact_meta(art) if art is not None else {}
        prompt = str(meta.get("hero_prompt") or meta.get("prompt") or "")
        card_parts = [f"ПЕРСОНАЖ: {entity.code} — {entity.name or ''}".strip(" —")]
        for label, keys in (
            ("ВНЕШНОСТЬ", ("look", "внешность")),
            ("ОДЕЖДА", ("clothes", "одежда")),
            ("ХАРАКТЕР", ("character", "характер")),
            ("ПРАВИЛА", ("rules", "правила")),
        ):
            value = next((attrs.get(k) for k in keys if attrs.get(k)), None)
            if value:
                card_parts.append(f"{label}: {_clip(value, 700)}")
        units.append(
            Unit(
                key=f"hero:{entity.code}",
                title=f"{entity.code} — {entity.name or ''}".strip(" —"),
                prompt=_clip(prompt, 5000),
                card="\n".join(card_parts),
                images=[image] if image else [],
                image_roles=["лист персонажа (avatar + turnaround)"],
                missing=image is None,
            )
        )
    return units


def item_artifact_code(art: Artifact) -> str:
    """Идентификатор generate_items: item_index, item_id или predmetN_<uuid>."""
    meta = _artifact_meta(art)
    index = meta.get("item_index")
    if isinstance(index, int) and not isinstance(index, bool) and index > 0:
        return f"predmet{index}"
    raw = str(meta.get("item_id") or Path(str(art.path or "")).stem)
    match = re.fullmatch(r"predmet([1-9]\d*)(?:_[a-zA-Z0-9-]+)?", raw)
    return f"predmet{int(match[1])}" if match else ""


async def collect_items(session, project: Project) -> list[Unit]:
    """Предметы по индексам генерации; GET не извлекает новые предметы через LLM."""
    rows = await session.execute(
        select(Entity).where(Entity.project_id == project.id, Entity.type.in_(["prop", "item"]))
        .order_by(Entity.sort_key, Entity.id)
    )
    entities = list(rows.scalars().all())
    descriptions = [d.strip() for d in (project.item_descriptions or []) if isinstance(d, str) and d.strip()]
    entity_texts: dict[str, Entity] = {}
    fallback: list[str] = []
    for entity in entities:
        attrs = _attrs(entity)
        description = str(attrs.get("description") or attrs.get("описание") or "").strip()
        name = (entity.name or "").strip()
        text = f"{name}: {description}" if name and description else description or name
        if text:
            entity_texts[text] = entity
            entity_texts[f"{name} — {description}" if description else name] = entity
            if text not in fallback:
                fallback.append(text)
    if not descriptions:
        descriptions = fallback
    by_code = _latest_by(
        [a for a in await _artifacts(session, project, ArtifactKind.item_reference)
         if not _artifact_meta(a).get("archived")], item_artifact_code,
    )
    codes = {f"predmet{i}" for i in range(1, len(descriptions) + 1)} | set(by_code)
    units: list[Unit] = []
    for code in sorted(codes, key=lambda c: int(c[7:])):
        index = int(code[7:])
        art = by_code.get(code)
        meta = _artifact_meta(art) if art is not None else {}
        description = descriptions[index - 1] if index <= len(descriptions) else str(meta.get("description") or "")
        entity = entity_texts.get(description)
        if entity is not None and not _is_live(_attrs(entity)):
            continue
        image = _resolve_path(project, art.path) if art is not None else None
        card = f"ПРЕДМЕТ: {code}\nОПИСАНИЕ: {description}"
        if entity is not None:
            card += f"\nКАРТОЧКА: {entity.code} — {entity.name or ''}\n{json.dumps(_attrs(entity), ensure_ascii=False)}"
        units.append(Unit(
            key=f"item:{code}", title=f"{code} — {entity.name if entity is not None else description}".strip(" —"),
            prompt=_clip(meta.get("prompt"), 5000), card=_clip(card, 3200),
            images=[image] if image else [], image_roles=["референс предмета"], missing=image is None,
        ))
    return units


async def collect_backgrounds(session, project: Project) -> list[Unit]:
    """Листы фонов 2×2: лист + референс локации + паспорт и условия видов."""
    entities = {
        e.code: e
        for e in await _entities(session, project, "background")
        if _attrs(e).get("background_plan_version") == 2
    }
    arts = await _artifacts(session, project, "background_reference")
    location_arts = await _artifacts(session, project, "location_reference")
    topdown = _latest_by(
        [a for a in location_arts if not _artifact_meta(a).get("archived")],
        lambda a: _artifact_meta(a).get("location_code"),
    )
    units: list[Unit] = []
    for art in sorted(arts, key=lambda a: a.id):
        meta = _artifact_meta(art)
        code = str(meta.get("background") or Path(str(art.path or "")).stem)
        loc_code = str(meta.get("location_code") or re.sub(r"-s\d+$", "", code))
        entity = entities.get(loc_code)
        attrs = _attrs(entity)
        sheet = _resolve_path(project, art.path)
        layout = meta.get("layout_reference") or {}
        ref_raw = layout.get("path") if isinstance(layout, dict) else None
        ref = _resolve_path(project, ref_raw) if ref_raw else None
        if ref is None and loc_code in topdown:
            ref = _resolve_path(project, topdown[loc_code].path)
        card_parts = [f"ФОН: {code} | локация {loc_code} — {attrs.get('место') or (entity.name if entity else '')}".strip()]
        if attrs.get("описание"):
            card_parts.append(f"ОПИСАНИЕ ЛОКАЦИИ (паспорт): {_clip(attrs['описание'], 3200)}")
        views = _views_text(attrs)
        if views:
            card_parts.append(f"ЧТО ДОЛЖНО БЫТЬ В КАЖДОЙ ПАНЕЛИ (вид → условия):\n{_clip(views, 2200)}")
        panels = meta.get("sheet_panels") or []
        if isinstance(panels, list) and panels:
            card_parts.append(f"ПАНЕЛИ ЛИСТА: {json.dumps(panels, ensure_ascii=False)}")
        images = [p for p in (sheet, ref) if p is not None]
        roles = []
        if sheet is not None:
            roles.append("лист фона (сетка 2×2, четыре ракурса)")
        if ref is not None:
            roles.append("референс локации (каноническая карточка)")
        units.append(
            Unit(
                key=f"bg:{code}",
                title=f"{code} — {attrs.get('место') or (entity.name if entity else '')}".strip(" —"),
                prompt=_clip(meta.get("prompt"), 4000),
                card="\n".join(card_parts),
                images=images,
                image_roles=roles,
                missing=sheet is None,
            )
        )
    return units


async def collect_frames(session, project: Project) -> list[Unit]:
    """Картинки кадров ноды «Картинки»: кадр + его промт + референсы фона/локации.

    Единица — конкретная картинка кадра: сцена (``frame:12``) или шот
    (``frame:12-s2``), если у кадра несколько картинок-шотов.
    """
    from app.models import Frame

    frames = (
        (
            await session.execute(
                select(Frame).where(Frame.project_id == project.id).order_by(Frame.number.asc())
            )
        )
        .scalars()
        .all()
    )
    arts = [
        art
        for art in await _artifacts(session, project, "scene_image")
        if str(art.path or "").strip()
    ]
    by_frame: dict[int, list[Any]] = {}
    for art in arts:
        by_frame.setdefault(int(art.frame_id or 0), []).append(art)
    bg_refs = _latest_by(
        [a for a in await _artifacts(session, project, "background_reference")],
        lambda a: _artifact_meta(a).get("background"),
    )
    loc_refs = _latest_by(
        [a for a in await _artifacts(session, project, "location_reference")
         if not _artifact_meta(a).get("archived")],
        lambda a: _artifact_meta(a).get("location_code"),
    )
    units: list[Unit] = []
    for frame in frames:
        frame_arts = sorted([art for art in arts if art.frame_id == frame.id or (
            not art.frame_id and str(_artifact_meta(art).get("frame_number")) == str(frame.number))], key=lambda a: a.id)
        stable_arts: dict[str, Artifact] = {}
        for art in frame_arts:
            info = _artifact_meta(art)
            raw = info.get("shot_id") or info.get("shot")
            stable_arts[str(raw or "scene")] = art
        for idx, art in enumerate(stable_arts.values()):
            meta = _artifact_meta(art)
            raw_shot = meta.get("shot_id") or meta.get("shot")
            shot = ""
            if isinstance(raw_shot, str) and raw_shot.startswith("S") and "-K" in raw_shot:
                shot = raw_shot
            elif idx:
                shot = f"s{idx + 1}"
            key = f"frame:{frame.number}" + (f"-{shot}" if shot else "")
            image = _resolve_path(project, art.path)
            attrs = dict(frame.attrs or {})
            card_parts = [f"КАДР #{frame.number}" + (f" | шот {shot}" if shot else "")]
            if frame.voiceover_text:
                card_parts.append(f"ТЕКСТ КАДРА: {_clip(frame.voiceover_text, 1200)}")
            if frame.meaning:
                card_parts.append(f"СМЫСЛ КАДРА: {_clip(frame.meaning, 800)}")
            plan = attrs.get("план") or attrs.get("plan") or attrs.get("shot_plan")
            if plan:
                card_parts.append(f"ПЛАН/КАМЕРА: {_clip(plan, 800)}")
            bg_code = str(meta.get("background") or attrs.get("background") or "").strip()
            # У шота свой промт картинки. ``frame.image_prompt`` хранит промт
            # только первого шота сцены: без этого K2–K4 проверялись по промту
            # K1 и получали ложный fail «должен быть общий план».
            shot_prompt = ""
            if shot:
                for raw_card in attrs.get("кадры") or []:
                    if not isinstance(raw_card, dict) or str(raw_card.get("id")) != shot:
                        continue
                    shot_prompt = str(raw_card.get("промт_картинки") or "").strip()
                    if not shot_prompt:
                        start = (raw_card.get("image_prompt") or {}).get("start") or {}
                        shot_prompt = str(start.get("prompt") or "").strip()
                    break
            # Фон шота — из привязки сцены: в карточке шота ``фон_код`` может
            # быть устаревшим, а проверке нужен тот лист/план, что реально
            # участвовал в генерации.
            if not bg_code and shot:
                binding = attrs.get("постановка_фонов") or {}
                if isinstance(binding, dict):
                    bg_code = str(binding.get("фон") or "").strip()
            images = [image] if image is not None else []
            roles = ["картинка кадра"]
            if bg_code and bg_code in bg_refs:
                ref = _resolve_path(project, bg_refs[bg_code].path)
                if ref is not None:
                    images.append(ref)
                    roles.append(
                        f"план локации {bg_code} (сверху)" if shot else f"лист фона {bg_code} (сетка ракурсов)"
                    )
                # Кадры-шоты одной сцены обязаны попасть в ОДИН запрос, иначе
                # агент не сравнит их между собой: лимит 8 вложений, поэтому
                # карточку локации к шотам не прикладываем.
                loc_code = re.sub(r"-s\d+$", "", bg_code)
                if not shot and loc_code in loc_refs:
                    top = _resolve_path(project, loc_refs[loc_code].path)
                    if top is not None:
                        images.append(top)
                        roles.append(f"карточка локации {loc_code}")
            units.append(
                Unit(
                    key=key,
                    title=f"кадр {frame.number}" + (f" · {shot}" if shot else ""),
                    prompt=_clip(shot_prompt or frame.image_prompt, 4000),
                    card="\n".join(card_parts),
                    images=images,
                    image_roles=roles,
                    missing=image is None,
                )
            )
    return units


COLLECTORS = {
    "locations": collect_locations,
    "heroes": collect_heroes,
    "items": collect_items,
    "backgrounds": collect_backgrounds,
    "frames": collect_frames,
}


async def list_units(session, project: Project, scope: str, unit_keys: list[str] | None = None) -> list[Unit]:
    collector = COLLECTORS.get(scope)
    if collector is None:
        raise ValueError(f"неизвестная нода проверки: {scope}")
    units = list({unit.key: unit for unit in await collector(session, project)}.values())
    if unit_keys:
        wanted = {str(k) for k in unit_keys}
        units = [u for u in units if u.key in wanted]
    return units


# ------------------------------------------------------------- промт агента


def _prompt_file(scope: str, agent: str) -> Path:
    name = (agent or "default").strip()
    if not name or "/" in name or "\\" in name or name.startswith("."):
        name = "default"
    return PROMPTS_ROOT / scope / f"{name}.md"


def list_agents(scope: str) -> list[str]:
    folder = PROMPTS_ROOT / scope
    if not folder.is_dir():
        return ["default"]
    names = sorted(p.stem for p in folder.glob("*.md") if not p.name.startswith("."))
    return names or ["default"]


def read_agent_prompt(scope: str, agent: str = "default") -> str:
    path = _prompt_file(scope, agent)
    if not path.is_file():
        path = _prompt_file(scope, "default")
    if not path.is_file():
        raise ValueError(f"нет промта проверки: prompts/check_sheets/{scope}/default.md")
    return path.read_text(encoding="utf-8")


#: Промт проверки правится руками из UI: держим границы, чтобы не залить мегабайты.
MAX_PROMPT_CHARS = 30_000


def save_agent_prompt(scope: str, agent: str, text: str) -> dict[str, Any]:
    """Сохранить промт проверки (правила механик) в prompts/check_sheets/<scope>/<agent>.md."""
    if scope not in SCOPES:
        raise ValueError(f"неизвестная нода проверки: {scope}")
    body = (text or "").replace("\r\n", "\n").strip()
    if not body:
        raise ValueError("промт пустой — сохранять нечего")
    if len(body) > MAX_PROMPT_CHARS:
        raise ValueError(f"промт длиннее {MAX_PROMPT_CHARS} символов")
    if "{{UNITS}}" not in body:
        raise ValueError("в промте нет плейсхолдера {{UNITS}} — агент не получит данные единиц")
    path = _prompt_file(scope, agent)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body + "\n", encoding="utf-8")
    return {"scope": scope, "agent": path.stem, "size": len(body), "path": str(path)}


def _units_block(group: list[Unit], start_no: int) -> tuple[str, list[Path]]:
    """Блоки единиц и вложения в порядке номеров (нумерация сквозная в запросе)."""
    lines: list[str] = []
    files: list[Path] = []
    counter = start_no
    for unit in group:
        lines.append(f"### unit: {unit.key}")
        if unit.missing:
            lines.append("КАРТИНКА: отсутствует — картинки нет, вердикт fail.")
        for idx, image in enumerate(unit.images):
            role = unit.image_roles[idx] if idx < len(unit.image_roles) else "картинка"
            lines.append(f"КАРТИНКА: вложение {counter} ({role})")
            files.append(image)
            counter += 1
        if unit.prompt:
            lines.append(f"ПРОМТ (что ушло в генерацию):\n{unit.prompt}")
        if unit.card:
            lines.append(f"КАРТОЧКА/ПАСПОРТ:\n{unit.card}")
        lines.append("")
    return "\n".join(lines).rstrip(), files


def build_request(agent_prompt: str, group: list[Unit], start_no: int = 1) -> tuple[str, list[Path]]:
    """Промт одного запроса + вложения ({{UNITS}} и {{REFS}} подставлены)."""
    units_text, files = _units_block(group, start_no)
    refs_lines: list[str] = []
    number = start_no
    for unit in group:
        for idx, image in enumerate(unit.images):
            role = unit.image_roles[idx] if idx < len(unit.image_roles) else "картинка"
            refs_lines.append(f"{number}. {unit.key} — {role}: {image.name}")
            number += 1
    refs = "\n".join(refs_lines) or "(вложений нет)"
    prompt = agent_prompt.replace("{{UNITS}}", units_text).replace("{{REFS}}", refs)
    prompt += (
        f"\n\n# ЕДИНИЦЫ ЭТОГО ЗАПРОСА\n"
        f"Проверяй ровно {len(group)} единиц(ы): {', '.join(u.key for u in group)}. "
        "Поле unit в ответе — ключ как в промте, без изменений."
    )
    return prompt, files


def _unit_text_len(unit: Unit) -> int:
    return len(unit.prompt) + len(unit.card)


def _group_units(units: list[Unit]) -> list[list[Unit]]:
    """Группы: не больше MAX_IMAGES вложений и MAX_TEXT_PER_REQUEST текста на запрос."""
    groups: list[list[Unit]] = []
    current: list[Unit] = []
    images = 0
    text = 0
    for unit in units:
        need = unit.image_count
        size = _unit_text_len(unit)
        if current and (images + need > MAX_IMAGES or text + size > MAX_TEXT_PER_REQUEST):
            groups.append(current)
            current, images, text = [], 0, 0
        current.append(unit)
        images += need
        text += size
    if current:
        groups.append(current)
    return groups


# --------------------------------------------------------------- вызов модели


#: Потолок стороны картинки для vision: 1441×2560 в PNG весит ~2.5 МБ, и
#: релей отвечает 524/timeout. Уменьшенная копия читается не хуже, а запрос
#: уходит быстро и дешевле.
VISION_MAX_SIDE = 1536
VISION_MAX_BYTES = 1_400_000


def _prepare_images(files: list[Path], cache_dir: Path) -> list[Path]:
    """Уменьшить картинки до потолка стороны/веса; ошибка уменьшения — отдать как есть."""
    from PIL import Image

    cache_dir.mkdir(parents=True, exist_ok=True)
    out: list[Path] = []
    for src in files:
        try:
            stat = src.stat()
        except OSError:
            out.append(src)
            continue
        key = f"{src.stem}-{stat.st_size}-{int(stat.st_mtime)}"
        target = cache_dir / f"{key}.jpg"
        if target.is_file():
            out.append(target)
            continue
        try:
            with Image.open(src) as img:
                img = img.convert("RGB")
                img.thumbnail((VISION_MAX_SIDE, VISION_MAX_SIDE), Image.Resampling.LANCZOS)
                quality = 88
                while True:
                    img.save(target, format="JPEG", quality=quality, optimize=True)
                    if target.stat().st_size <= VISION_MAX_BYTES or quality <= 70:
                        break
                    quality -= 8
        except Exception:  # noqa: BLE001 — не смогли сжать: отправляем оригинал
            logger.warning("node check: не сжалась картинка {}", src)
            out.append(src)
            continue
        out.append(target)
    return out


async def _ask(project_id: int, prompt: str, files: list[Path]) -> tuple[Any, str]:
    """Vision выбранной моделью проверки; один repair контракта тем же маршрутом.

    Ошибка провайдера или его настройки завершает проверку видимой ошибкой.
    Общий текстовый маршрут для проверки картинок не используется.
    """
    from app.contracts.errors import LlmContractError
    from app.contracts.node_sheet_check import NODE_SHEET_CHECK
    from app.services.gpt_client import get_gpt_client
    from app.services.montage_check_images import check_llm_override, check_model_spec

    if check_model_spec() is None:
        raise RuntimeError("модель проверки картинок не настроена или отсутствует ключ провайдера")
    client = get_gpt_client()
    schema = NODE_SHEET_CHECK.response_schema()

    async def call(text: str) -> Any:
        with check_llm_override():
            reply = await client.ask_with_files(
                text,
                files,
                project_id=project_id,
                timeout=PREFERRED_TIMEOUT_S,
                max_retries=1,
                response_schema=schema,
            )
        return NODE_SHEET_CHECK.parse(reply or "").payload

    try:
        return await call(prompt), _model_label()
    except LlmContractError as exc:
        logger.warning("node check #{}: ответ не прошёл контракт ({}), repair", project_id, exc)
        repair = (
            f"{prompt}\n\n# ПОВТОР\nПредыдущий ответ не прошёл схему ответа:\n{exc}\n"
            "Верни строго JSON-объект по описанной схеме, без markdown и текста вокруг."
        )
        return await call(repair), _model_label()


# ------------------------------------------------------------- хранилище


def read_scope_state(project: Project, scope: str) -> dict[str, Any]:
    meta = project.meta if isinstance(project.meta, dict) else {}
    raw_checks = meta.get(META_KEY)
    checks: dict[str, Any] = raw_checks if isinstance(raw_checks, dict) else {}
    raw_state = checks.get(scope)
    state: dict[str, Any] = raw_state if isinstance(raw_state, dict) else {}
    return {
        "job": dict(state.get("job") or {"status": "idle"}),
        "units": dict(state.get("units") or {}),
        "order": list(state.get("order") or []),
        "summary": state.get("summary"),
        "checked_at": state.get("checked_at"),
        "model": state.get("model"),
        "orders": dict(state.get("orders") or {}),
        "settings": get_settings(project, scope),
    }


def _write_scope(project: Project, scope: str, *, job: dict[str, Any] | None = None,
                 units: dict[str, Any] | None = None, order: list[str] | None = None,
                 summary: str | None = None, checked_at: str | None = None,
                 model: str | None = None,
                 settings: dict[str, Any] | None = None) -> None:
    meta = dict(project.meta or {})
    checks = dict(meta.get(META_KEY) or {})
    state = dict(checks.get(scope) or {})
    if units is not None:
        merged = dict(state.get("units") or {})
        merged.update(units)
        state["units"] = merged
    if job is not None:
        state["job"] = job
    if order is not None:
        state["order"] = order
    if summary is not None:
        state["summary"] = summary
    if checked_at is not None:
        state["checked_at"] = checked_at
    if model is not None:
        state["model"] = model
    if settings is not None:
        state["settings"] = normalize_settings(settings)
    checks[scope] = state
    meta[META_KEY] = checks
    project.meta = meta
    flag_modified(project, "meta")


def _model_label() -> str:
    from app.settings import settings

    return str(getattr(settings, "image_check_model", "") or "") or "общий маршрут"


# ------------------------------------------------------- вердикты и история


def _verdict_from_cell(cell: Any, *, cycle: int, now: str, mechanics: list[dict] | None = None) -> dict[str, Any]:
    """Клетка ответа агента → вердикт единицы (плюс номер цикла)."""
    problems = [str(p).strip() for p in (getattr(cell, "problems", None) or []) if str(p).strip()]
    prompt_match = bool(getattr(cell, "prompt_match", True))
    verdict = str(getattr(cell, "verdict", "fail") or "fail")
    if verdict not in {"pass", "fail"}:
        verdict = "fail"
    if not prompt_match and verdict == "pass":
        verdict = "fail"
        if not any("промт" in p.lower() for p in problems):
            problems.append("картинка не соответствует промту")
    scores = [item.model_dump() if hasattr(item, "model_dump") else dict(item)
              for item in getattr(cell, "mechanic_scores", []) or []]
    enabled = [item for item in mechanics or [] if item["enabled"]]
    by_id = {item["id"]: item for item in scores}
    missing = [item["id"] for item in enabled if item["id"] not in by_id]
    duplicate = len(by_id) != len(scores)
    if missing or duplicate:
        raise RuntimeError("ошибка анализа: нет оценки включённых механик " + ", ".join(missing)
                           if missing else "ошибка анализа: повторяющиеся оценки механик")
    if mechanics is not None:
        verdict = "fail" if any(by_id[item["id"]]["score"] < item["threshold"] for item in enabled) else "pass"
        scores = [by_id[item["id"]] for item in enabled]
    percent = sum(item["score"] for item in scores) / len(scores) if scores else getattr(cell, "score_percent", None)
    if percent is None and getattr(cell, "score", None) is not None:
        percent = cell.score * 100
    regen = (getattr(cell, "regen_prompt", None) or "").strip()
    return {
        "cycle": cycle,
        "verdict": verdict,
        "score": percent / 100 if percent is not None else None,
        "score_percent": percent,
        "mechanic_scores": scores,
        "prompt_match": prompt_match,
        "problems": problems[:12],
        "regen_prompt": regen if verdict == "fail" else None,
        "checked_at": now,
    }


def _missing_verdict(problem: str, *, cycle: int, now: str) -> dict[str, Any]:
    return {
        "cycle": cycle,
        "verdict": "fail",
        "score": None,
        "prompt_match": False,
        "problems": [problem],
        "regen_prompt": None,
        "checked_at": now,
    }


def _apply_verdict(prev: dict[str, Any] | None, entry: dict[str, Any]) -> dict[str, Any]:
    """Свежий вердикт поверх состояния единицы + запись в историю циклов.

    Плоские поля (verdict/score/problems/regen_prompt/checked_at) остаются для
    старого UI и кода, история — новый слой: ``[{cycle, verdict, score, problems,
    regen_prompt, checked_at}]``.
    """
    state = dict(prev or {})
    history = [h for h in (state.get("history") or []) if isinstance(h, dict)]
    import copy

    history.append(copy.deepcopy(entry))
    state.update(dict(entry))
    state["history"] = history[-HISTORY_LIMIT:]
    return state


def _with_regen_problem(state: dict[str, Any], exc: BaseException, *, cycle: int) -> dict[str, Any]:
    """Перегенерация не удалась: ошибку — в problems, вердикт не трогаем."""
    updated = dict(state)
    problems = list(updated.get("problems") or [])
    problems.append(f"перегенерация не удалась: {exc}")
    updated["problems"] = problems[:12]
    updated["regen_round"] = max(int(updated.get("regen_round") or 0), cycle - 1)
    updated["checked_at"] = _utc_now()
    return updated


# ------------------------------------------------------- цикл перегенерации


def _load_regen():
    """Ленивый импорт регенерации: модуль делает соседняя задача, его может не быть.

    Импорт внутри функции намеренный — без модуля проверка обязана работать в notify.
    """
    from app.services.node_check_regen import regen_unit

    return regen_unit


async def _regen_unit(project_id: int, scope: str, unit_key: str, regen_prompt: str | None) -> Any:
    regen = _load_regen()
    return await regen(project_id, scope, unit_key, regen_prompt)


def _recheck_unit(base: Unit, new_path: Any) -> Unit:
    """Единица для перепроверки: первая картинка — свежий файл, остальные — референсы."""
    target = Path(new_path) if new_path else None
    if target is None or not target.is_file():
        return base
    images = list(base.images)
    if images and images[0] == target:
        return base
    rest = [img for img in images[1:] if img != target]
    roles = list(base.image_roles)
    role = roles[0] if roles else "картинка"
    rest_roles = roles[1:] if len(roles) > 1 else []
    while len(rest_roles) < len(rest):
        rest_roles.append("картинка")
    return replace(
        base,
        images=[target, *rest],
        image_roles=[role, *rest_roles],
        missing=False,
    )


async def _reload_unit(project_id: int, scope: str, unit_key: str) -> Unit | None:
    """Перечитать единицу из БД: после регенерации путь к картинке мог смениться."""
    async with session_scope() as session:
        project = await session.get(Project, project_id)
        if project is None:
            return None
        units = await list_units(session, project, scope, [unit_key])
    return units[0] if units else None


async def _store_units(project_id: int, scope: str, patch: dict[str, Any]) -> None:
    """Сохранить состояния единиц в meta сразу, не дожидаясь конца прогона."""
    if not patch:
        return
    async with session_scope() as session:
        project = await session.get(Project, project_id)
        if project is None:
            return
        _write_scope(project, scope, units={key: dict(value) for key, value in patch.items()})


# ------------------------------------------------------------- автозапуск


def _parse_ts(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _unit_stamp(unit: Unit) -> datetime | None:
    """Самая свежая картинка единицы на диске (mtime)."""
    stamps: list[datetime] = []
    for image in unit.images:
        try:
            stamps.append(datetime.fromtimestamp(image.stat().st_mtime, UTC))
        except OSError:
            continue
    return max(stamps) if stamps else None


def _is_new_unit(unit: Unit, verdict: dict[str, Any] | None) -> bool:
    """Появилась ли картинка после последнего вердикта.

    Нет вердикта — единица новая. Не вышло прочитать mtime файла — верим
    вердикту (иначе автопроверка дёргала бы одни и те же карточки).
    """
    if not verdict:
        return True
    checked = _parse_ts(verdict.get("checked_at"))
    if checked is None:
        return True
    stamp = _unit_stamp(unit)
    return stamp is not None and stamp > checked


def notify_new_image(project_id: int, scope: str, unit_key: str | None = None) -> None:
    """Хук генерации: после появления нового файла ноды поставить автопроверку.

    Вызывать из мест, где картинка ноды уже лежит на диске (регенерация карточки,
    рендер листа). Во время прогона уведомления накапливаются в очереди:
    вся логика в :func:enqueue_auto_check, здесь только фоновая задача, чтобы
    HTTP-запрос не ждал vision.

    ``unit_key`` сужает проверку до перегенерированной карточки: одна перерисовка
    не должна тянуть в vision весь лист.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:  # не в event loop — например, из скрипта
        return
    loop.create_task(
        _auto_check_when_ready(project_id, scope, unit_key),
        name=f"node-check-auto-{scope}-{project_id}",
    )


async def _auto_check_when_ready(
    project_id: int, scope: str, unit_key: str | None, attempts: int = 5
) -> dict[str, Any]:
    """Автопроверка сразу после записи картинки, но после её коммита.

    Генерация зовёт хук ещё внутри своей транзакции: артефакт/файл уже есть, а
    база ещё не видит строку, и первый заход отвечает «новых картинок нет».
    Поэтому повторяем короткими шагами, пока картинка не станет видимой.
    """
    return await _auto_check_keys_when_ready(
        project_id, scope, [unit_key] if unit_key else None, attempts
    )


async def _auto_check_keys_when_ready(
    project_id: int, scope: str, unit_keys: list[str] | None, attempts: int = 5
) -> dict[str, Any]:
    result: dict[str, Any] = {"started": False, "reason": "не запускалось"}
    for attempt in range(attempts):
        if attempt:
            await asyncio.sleep(1.5)
        result = await enqueue_auto_check(
            project_id, scope, unit_keys=unit_keys
        )
        if result.get("started") or result.get("queued"):
            return result
        if result.get("reason") != "новых картинок нет":
            return result
    return result


async def enqueue_auto_check(
    project_id: int, scope: str, unit_keys: list[str] | None = None
) -> dict[str, Any]:
    """Автопроверка новых картинок ноды.

    Хук генерации/перегенерации карточки вызывает её после появления файла:
    если в настройках включён ``auto_check`` и прогон не идёт — в проверку идут
    единицы, у которых картинка новее последнего вердикта (или вердикта нет).
    ``unit_keys`` сужает набор до перегенерированной карточки.
    """
    name = (scope or "").strip().lower()
    if name not in SCOPES:
        return {"started": False, "reason": f"неизвестная нода проверки: {scope}"}
    async with session_scope() as session:
        project = await session.get(Project, project_id)
        if project is None:
            return {"started": False, "reason": f"проект #{project_id} не найден"}
        config = get_settings(project, name)
        if not config["auto_check"]:
            return {"started": False, "reason": "автопроверка выключена", "settings": config}
        if is_running(project_id, name):
            _queue_auto_check(project_id, name, unit_keys)
            return {"started": False, "queued": True, "reason": "проверка уже идёт", "settings": config}
        state = read_scope_state(project, name)
        units = await list_units(session, project, name)
    verdicts = state["units"]
    wanted = {key for key in (unit_keys or []) if key}
    pool = [unit for unit in units if not wanted or unit.key in wanted]
    new_keys = [
        unit.key for unit in pool
        if not unit.missing and unit.images and unit.images[0].is_file()
        and _is_new_unit(unit, verdicts.get(unit.key) or {})
    ]
    if not new_keys:
        return {"started": False, "reason": "новых картинок нет", "settings": config}
    # list_units awaits the DB: another notification may have started a check.
    if is_running(project_id, name):
        _queue_auto_check(project_id, name, unit_keys)
        return {"started": False, "queued": True, "reason": "проверка уже идёт", "settings": config}
    spawn_check(project_id, name, new_keys, config["agent"])
    return {"started": True, "unit_keys": new_keys, "settings": config}


# ------------------------------------------------------------------- прогон

_tasks: dict[tuple[int, str], asyncio.Task[None]] = {}
# None means a scope-wide notification; otherwise keys are coalesced.
_pending_auto: dict[tuple[int, str], set[str] | None] = {}


def _queue_auto_check(project_id: int, scope: str, unit_keys: list[str] | None) -> None:
    key = (project_id, scope)
    wanted = {item for item in (unit_keys or []) if item}
    if key not in _pending_auto:
        _pending_auto[key] = wanted or None
    elif not wanted:
        _pending_auto[key] = None
    else:
        pending = _pending_auto[key]
        if pending is not None:
            pending.update(wanted)


async def _run_and_drain(
    project_id: int, scope: str, unit_keys: list[str] | None, agent: str
) -> None:
    key = (project_id, scope)
    owner = asyncio.current_task()
    try:
        await _run(project_id, scope, unit_keys, agent)
    except asyncio.CancelledError:
        _pending_auto.pop(key, None)
        raise
    finally:
        # Never remove a newer task registered under the same scope.
        if _tasks.get(key) is owner:
            _tasks.pop(key, None)
    # Consume only actual notifications; provider errors never schedule themselves.
    if key in _pending_auto:
        pending = _pending_auto.pop(key)
        await _auto_check_keys_when_ready(
            project_id, scope, sorted(pending) if pending is not None else None
        )


def is_running(project_id: int, scope: str) -> bool:
    task = _tasks.get((project_id, scope))
    return task is not None and not task.done()


def spawn_check(project_id: int, scope: str, unit_keys: list[str] | None = None, agent: str = "default") -> asyncio.Task[None]:
    key = (project_id, scope)
    prev = _tasks.get(key)
    if prev is not None and not prev.done():
        return prev
    task = asyncio.create_task(_run_and_drain(project_id, scope, unit_keys, agent), name=f"node-check-{scope}-{project_id}")
    _tasks[key] = task
    return task


async def cancel_check(project_id: int, scope: str) -> bool:
    _pending_auto.pop((project_id, scope), None)
    task = _tasks.get((project_id, scope))
    cancelled = False
    if task is not None and not task.done():
        task.cancel()
        cancelled = True
    try:
        async with session_scope() as session:
            project = await session.get(Project, project_id)
            if project is None:
                return cancelled
            state = read_scope_state(project, scope)
            job = dict(state["job"])
            if job.get("status") != "running":
                return cancelled
            job.update({"status": "cancelled", "error": "остановлено пользователем", "finished_at": _utc_now()})
            _write_scope(project, scope, job=job)
        cancelled = True
    except Exception as exc:  # noqa: BLE001
        logger.warning("node check cancel #{} {}: {}", project_id, scope, exc)
    return cancelled


async def _set_job(project_id: int, scope: str, patch: dict[str, Any], *, retries: int = 6) -> None:
    last: BaseException | None = None
    for attempt in range(1, retries + 1):
        try:
            async with session_scope() as session:
                project = await session.get(Project, project_id)
                if project is None:
                    return
                state = read_scope_state(project, scope)
                job = dict(state["job"])
                job.update(patch)
                _write_scope(project, scope, job=job)
            return
        except Exception as exc:  # noqa: BLE001
            last = exc
            from app.services.db_busy import is_db_busy

            if is_db_busy(exc) and attempt < retries:
                await asyncio.sleep(min(1.5 * attempt, 8.0))
                continue
            raise
    if last is not None:
        raise last


def _scope_from_key(key: str) -> str:
    return {"loc": "locations", "hero": "heroes", "item": "items", "bg": "backgrounds", "frame": "frames"}[key.split(":", 1)[0]]


async def _check_group(
    project_id: int,
    agent_prompt: str,
    group: list[Unit],
    start_no: int,
    cache_dir: Path,
    *,
    cycle: int = 1,
    mechanics: list[dict] | None = None,
) -> tuple[dict[str, dict[str, Any]], int, str, str]:
    """Один vision-запрос по группе единиц.

    Возвращает вердикты по ключам, следующий номер вложения, summary и метку
    маршрута модели. Картинок нет вовсе — вердикты не выдумываем: fail с причиной.
    """
    from app.services.node_check_variants import snapshot

    snapshots = {u.key: snapshot(u.images[0], unit_key=u.key, cycle=cycle)
                 for u in group if not u.missing and u.images and u.images[0].is_file()}
    frozen_group = [_recheck_unit(u, snapshots[u.key]["path"]) if u.key in snapshots else u for u in group]
    prompt, files = build_request(agent_prompt, frozen_group, start_no)
    files = _prepare_images(files, cache_dir)
    now = _utc_now()
    if not files:
        return (
            {unit.key: _missing_verdict("картинки нет — проверять нечего", cycle=cycle, now=now) for unit in group},
            start_no,
            "",
            "",
        )
    report, route_label = await _ask(project_id, prompt, files)
    by_unit: dict[str, Any] = {}
    for cell in getattr(report, "cells", []) or []:
        by_unit[str(getattr(cell, "unit", "") or "").strip()] = cell
    out: dict[str, dict[str, Any]] = {}
    for unit in group:
        cell = by_unit.get(unit.key)
        if cell is None:
            raise RuntimeError(f"ошибка анализа: агент не вернул оценки единицы {unit.key}")
        out[unit.key] = _verdict_from_cell(cell, cycle=cycle, now=now, mechanics=mechanics)
        if unit.key in snapshots:
            image = snapshots[unit.key]
            out[unit.key].update(variant_id=image["id"], image_path=image["path"],
                                 image_sha256=image["image_sha256"], original_path=image["original_path"])
            async with session_scope() as session:
                project = await session.get(Project, project_id)
                if project is not None:
                    from app.services.node_check_variants import capture_context

                    await capture_context(session, project, _scope_from_key(unit.key), unit.key, image)
                    out[unit.key].update({key: image[key] for key in ("artifact_meta", "artifact_id", "publication") if key in image})
    return out, start_no + len(files), str(getattr(report, "summary", "") or "").strip(), route_label


async def _run(project_id: int, scope: str, unit_keys: list[str] | None, agent: str) -> None:
    await _set_job(
        project_id,
        scope,
        {
            "status": "running",
            "started_at": _utc_now(),
            "finished_at": None,
            "error": None,
            "units_total": 0,
            "units_done": 0,
            "groups_total": 0,
            "groups_done": 0,
            "mode": None,
            "cycle": 0,
            "cycle_of": 0,
            "unit": None,
            "action": None,
            "last_action": None,
        },
    )
    try:
        async with session_scope() as session:
            project = await session.get(Project, project_id)
            if project is None:
                raise RuntimeError(f"проект #{project_id} не найден")
            check_settings = get_settings(project, scope)
            units = await list_units(session, project, scope, unit_keys)
            agent_prompt = apply_mechanics(read_agent_prompt(scope, agent), scope, check_settings)
            project_dir = str(project.data_dir)
            previous_results = read_scope_state(project, scope)["units"]

        mode = str(check_settings["mode"])
        # Цикл 1 — первичная проверка. Дальше на каждый цикл: регенерация карточки
        # и перепроверка ТОЛЬКО её (не всей группы), пока есть fail и regen_prompt.
        max_cycles = int(check_settings["max_cycles"]) if mode == "auto" else 1
        order = [u.key for u in units]
        groups = _group_units(units)
        cache_dir = Path(project_dir) / ".cache" / "node_check"
        await _set_job(
            project_id,
            scope,
            {
                "mode": mode,
                "cycle": 1,
                "cycle_of": max_cycles,
                "units_total": len(units),
                "groups_total": len(groups),
                "units_done": 0,
                "groups_done": 0,
            },
        )
        results: dict[str, dict[str, Any]] = {}
        active_mechanics = mechanics_for(scope, check_settings)
        thresholds = {m["id"]: m["threshold"] for m in active_mechanics if m["enabled"]}
        from app.services.node_check_variants import activate, add_evaluation
        summaries: list[str] = []
        model_label = ""
        start_no = 1
        done_units = 0
        degraded = False
        for index, group in enumerate(groups, start=1):
            entries, start_no, summary, route_label = await _check_group(
                project_id, agent_prompt, group, start_no, cache_dir, cycle=1, mechanics=active_mechanics
            )
            if route_label:
                model_label = route_label
            if summary:
                summaries.append(summary)
            for unit in group:
                entry = entries.get(unit.key) or _missing_verdict(
                    "агент не вернул вердикт по единице", cycle=1, now=_utc_now()
                )
                results[unit.key] = add_evaluation(_apply_verdict(previous_results.get(unit.key), entry), entry, thresholds)
            done_units += len(group)
            await _store_units(project_id, scope, {unit.key: results[unit.key] for unit in group})
            await _set_job(
                project_id,
                scope,
                {
                    "groups_done": index,
                    "units_done": done_units,
                    "cycle": 1,
                    "cycle_of": 1 if degraded else max_cycles,
                    "action": "checked",
                    "last_action": f"проверено {done_units}/{len(units)}",
                },
            )
            if mode != "auto" or max_cycles < 2:
                continue
            for unit in group:
                for cycle in range(2, max_cycles + 1):
                    state = results.get(unit.key) or {}
                    if degraded or state.get("verdict") != "fail":
                        break
                    if not str(state.get("regen_prompt") or "").strip():
                        break
                    regen_prompt = str(state["regen_prompt"]).strip()
                    await _set_job(
                        project_id,
                        scope,
                        {
                            "cycle": cycle,
                            "cycle_of": max_cycles,
                            "unit": unit.key,
                            "action": "regenerated",
                            "last_action": f"цикл {cycle}/{max_cycles}: регенерация {unit.title or unit.key}",
                        },
                    )
                    try:
                        new_path = await _regen_unit(project_id, scope, unit.key, regen_prompt)
                    except ImportError:
                        degraded = True
                        logger.warning(
                            "node check {} #{}: модуль регенерации недоступен — остаёмся в notify",
                            scope,
                            project_id,
                        )
                        await _set_job(project_id, scope, {"mode": "notify", "error": "регенерация недоступна"})
                        break
                    except Exception as exc:  # noqa: BLE001 — один юнит не должен ронять прогон
                        logger.exception("node check {} #{}: регенерация {} не удалась", scope, project_id, unit.key)
                        results[unit.key] = _with_regen_problem(state, exc, cycle=cycle)
                        await _store_units(project_id, scope, {unit.key: results[unit.key]})
                        await _set_job(
                            project_id,
                            scope,
                            {
                                "cycle": cycle,
                                "cycle_of": max_cycles,
                                "unit": unit.key,
                                "action": "regen_failed",
                                "last_action": f"цикл {cycle}/{max_cycles}: регенерация {unit.key} не удалась",
                            },
                        )
                        break
                    fresh = await _reload_unit(project_id, scope, unit.key) or unit
                    recheck = _recheck_unit(fresh, new_path)
                    entries, _next_no, _summary, route_label = await _check_group(
                        project_id, agent_prompt, [recheck], 1, cache_dir, cycle=cycle, mechanics=active_mechanics
                    )
                    if route_label:
                        model_label = route_label
                    entry = entries.get(unit.key) or _missing_verdict(
                        "агент не вернул вердикт по единице", cycle=cycle, now=_utc_now()
                    )
                    updated = add_evaluation(_apply_verdict(state, entry), entry, thresholds)
                    updated["regen_round"] = cycle - 1
                    updated["regen_prompt_used"] = regen_prompt
                    results[unit.key] = updated
                    await _store_units(project_id, scope, {unit.key: updated})
                    await _set_job(
                        project_id,
                        scope,
                        {
                            "cycle": cycle,
                            "cycle_of": max_cycles,
                            "unit": unit.key,
                            "action": "rechecked",
                            "last_action": f"цикл {cycle}/{max_cycles}: перепроверка {unit.key}",
                        },
                    )

        checked_at = _utc_now()
        async with session_scope() as session:
            project = await session.get(Project, project_id)
            if project is None:
                return
            for key, result in results.items():
                variants = result.get("variants") or []
                best = next((v for v in variants if v["id"] == result.get("best_variant_id")), None)
                if mode == "auto" and best:
                    if check_settings["best_variant_mode"] == "auto":
                        await activate(session, project, scope, key, result, best)
                    else:
                        result["needs_variant_approval"] = True
                        result["recommended_variant_id"] = best["id"]
            _write_scope(
                project,
                scope,
                units=results,
                order=order,
                summary=" ".join(summaries)[:600] or None,
                checked_at=checked_at,
                model=model_label or _model_label(),
            )
            state = read_scope_state(project, scope)
            job = dict(state["job"])
            last_cycle = max((int((results.get(key) or {}).get("cycle") or 1) for key in results), default=1)
            job.update(
                {
                    "status": "done",
                    "finished_at": checked_at,
                    "error": job.get("error") if degraded else None,
                    "mode": job.get("mode") if degraded else mode,
                    "units_done": len(results),
                    "groups_done": len(groups),
                    "cycle": last_cycle,
                    "action": "done",
                    "last_action": f"проверено {len(results)}/{len(units)}",
                }
            )
            _write_scope(project, scope, job=job)
    except asyncio.CancelledError:
        logger.info("node check {} #{} cancelled", scope, project_id)
        with contextlib.suppress(Exception):
            await _set_job(project_id, scope, {"status": "cancelled", "error": "остановлено пользователем", "finished_at": _utc_now()})
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("node check {} #{} failed", scope, project_id)
        msg = str(exc)
        from app.services.db_busy import is_db_busy

        if is_db_busy(exc):
            msg = "база занята — повтори через пару секунд"
        with contextlib.suppress(Exception):
            await _set_job(project_id, scope, {"status": "error", "error": msg, "finished_at": _utc_now()})


# ------------------------------------------------------------------ чтение


def _file_url(path: Path | None) -> str | None:
    if path is None or not path.is_file():
        return None
    try:
        mtime_i = int(path.stat().st_mtime)
    except OSError:
        mtime_i = 0
    return f"/api/files?path={quote(str(path), safe='')}&v={mtime_i}"


async def get_payload(session, project: Project, scope: str) -> dict[str, Any]:
    """Что отдать UI: единицы (с картинками) + последние вердикты + статус прогона."""
    from app.services.node_check_variants import payload as variant_payload

    state = read_scope_state(project, scope)
    units = await list_units(session, project, scope)
    results = state["units"]
    job = dict(state["job"])
    if job.get("status") == "running" and not is_running(project.id, scope):
        job.update({"status": "error", "error": job.get("error") or "прогон прерван", "finished_at": _utc_now()})
    out_units: list[dict[str, Any]] = []
    for unit in units:
        verdict = results.get(unit.key) or {}
        out_units.append(
            {
                "key": unit.key,
                "title": unit.title,
                "image_url": _file_url(unit.images[0] if unit.images else None),
                "images": [
                    {"url": _file_url(image), "role": unit.image_roles[idx] if idx < len(unit.image_roles) else "картинка"}
                    for idx, image in enumerate(unit.images)
                ],
                "missing": unit.missing,
                "verdict": verdict.get("verdict"),
                "score": verdict.get("score"),
                "score_percent": verdict.get("score_percent"),
                "mechanic_scores": verdict.get("mechanic_scores") or [],
                **variant_payload(verdict),
                "prompt_match": verdict.get("prompt_match"),
                "problems": list(verdict.get("problems") or []),
                "regen_prompt": verdict.get("regen_prompt"),
                "checked_at": verdict.get("checked_at"),
                # Новые поля для панели с циклами. Старый UI их просто не читает.
                "cycle": verdict.get("cycle"),
                "regen_round": verdict.get("regen_round"),
                "regen_prompt_used": verdict.get("regen_prompt_used"),
                "history": [dict(entry) for entry in verdict.get("history") or [] if isinstance(entry, dict)],
            }
        )
    return {
        "scope": scope,
        "agents": list_agents(scope),
        "job": job,
        "units": out_units,
        "summary": state.get("summary"),
        "checked_at": state.get("checked_at"),
        "model": state.get("model"),
        # Настройки режима проверки: старое UI без них работает как раньше (notify).
        "settings": state["settings"],
        # Механики (правила) списком: что проверяем и что владелец выключил.
        "mechanics": mechanics_for(scope, state["settings"]),
    }
