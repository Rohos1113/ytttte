"""Проверка картинок по нодам: настройки, группировка, вердикты, циклы, автозапуск.

Сети и живых вызовов тут нет: vision-модель подменяется ``_ask``, регенерация —
``_load_regen``. База — изолированный in-memory SQLite из ``tests/conftest.py``.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from app.contracts.node_sheet_check import NODE_SHEET_CHECK, NodeCheckCell, NodeCheckReport
from app.db import session_scope
from app.models import Artifact, ArtifactKind, Entity, Project, ProjectStatus
from app.services import node_sheet_check as nsc


def _png(path: Path, color: str = "grey") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), color).save(path, format="PNG")
    return path


def _unit(
    tmp_path: Path,
    key: str = "loc:f16",
    image: str = "image.png",
    *,
    card: str = "",
    prompt: str = "",
) -> nsc.Unit:
    path = _png(tmp_path / image)
    return nsc.Unit(key=key, title=key, prompt=prompt, card=card, images=[path], image_roles=["карточка"])


async def _make_project(meta: dict | None = None) -> int:
    async with session_scope() as session:
        project = Project(
            slug=f"node-check-{uuid.uuid4().hex[:10]}",
            topic="t",
            status=ProjectStatus.new,
            meta=dict(meta or {}),
        )
        session.add(project)
        await session.commit()
        return project.id


# ------------------------------------------------------------------ настройки


def test_normalize_settings_defaults_and_clamp():
    assert nsc.normalize_settings(None) == {
        "mode": "notify",
        "auto_check": False,
        "max_cycles": 2,
        "agent": "default",
        "mechanics": {},
        "severity": {},
        "thresholds": {},
        "best_variant_mode": "confirm",
        "rule_texts": {},
        "custom_mechanics": [],
    }
    # Мусор из meta не должен ронять проверку: неизвестный режим → notify,
    # циклы зажимаются в 1..5, пустой агент → default.
    assert nsc.normalize_settings({"mode": "wat", "max_cycles": 0, "agent": "  "}) == {
        "mode": "notify",
        "auto_check": False,
        "max_cycles": 1,
        "agent": "default",
        "mechanics": {},
        "severity": {},
        "thresholds": {},
        "best_variant_mode": "confirm",
        "rule_texts": {},
        "custom_mechanics": [],
    }
    assert nsc.normalize_settings({"max_cycles": 99})["max_cycles"] == nsc.MAX_CYCLES
    auto = nsc.normalize_settings({"mode": "AUTO", "auto_check": "true", "max_cycles": "3"})
    assert auto["mode"] == "auto" and auto["auto_check"] is True and auto["max_cycles"] == 3


def test_mechanics_default_on_and_switch_off():
    """Каждая механика — свой кусок промта: выключил — фрагмент исчез из задания."""
    items = nsc.mechanics_for("frames")
    assert items and all(item["enabled"] for item in items)
    assert {item["id"] for item in items} >= {"check_1", "check_2", "scene_1"}
    assert all(item["rule"] for item in items)

    first = items[0]
    settings = nsc.normalize_settings({"mechanics": {first["id"]: False}})
    assert settings["mechanics"] == {first["id"]: False}
    # Неизвестный id не ломает нормализацию: механик у ноды столько же.
    noisy = nsc.normalize_settings({"mechanics": {first["id"]: False, "нет-такой": True}})
    assert len(nsc.mechanics_for("frames", noisy)) == len(items)

    off = next(item for item in nsc.mechanics_for("frames", settings) if item["id"] == first["id"])
    assert off["enabled"] is False
    assert first["rule"] not in nsc.mechanics_block("frames", settings)
    assert first["rule"] in nsc.mechanics_block("frames")
    # Остальные правила на месте.
    assert items[1]["rule"] in nsc.mechanics_block("frames", settings)


def test_mechanic_has_real_rule_text_and_three_severities():
    """Правило = кусок промта; реакция critical/attention/ignore и правка текста."""
    items = nsc.mechanics_for("locations")
    assert items and all(item["rule"] for item in items)
    assert all(item["severity"] == "critical" for item in items)
    assert [item["group"] for item in items][:1] == ["check"]

    ids = [item["id"] for item in items]
    attention_id, ignore_id, plain_id = ids[0], ids[1], ids[2]
    settings = nsc.normalize_settings(
        {
            "severity": {attention_id: "attention", ignore_id: "ignore"},
            "rule_texts": {attention_id: "Мой текст правила про текстуры"},
        }
    )
    by_id = {item["id"]: item for item in nsc.mechanics_for("locations", settings)}
    assert by_id[attention_id]["severity"] == "attention"
    assert by_id[attention_id]["severity_title"] == "требует внимания"
    assert by_id[attention_id]["rule"] == "Мой текст правила про текстуры"
    assert by_id[attention_id]["edited"] is True
    # «игнорировать» гасит механику так же, как выключенный переключатель.
    assert by_id[ignore_id]["enabled"] is False
    assert by_id[plain_id]["rule"] != "Мой текст правила про текстуры"

    block = nsc.mechanics_block("locations", settings)
    # В промт попала правка владельца и метка «внимание», а игнор исчез совсем.
    assert "Мой текст правила про текстуры" in block
    assert "внимание: " in block
    assert by_id[ignore_id]["rule"] not in block
    assert "ПРОВЕРЬ" in block and "СВЕРКА КАДРОВ МЕЖДУ СОБОЙ" in block
    # Правила идут нумерованным списком, а не плоскими маркерами.
    assert "\n1. " in block

    # Мусор в severity/rule_texts не ломает чтение старых проектов.
    dirty = nsc.normalize_settings({"severity": {"check_1": "wat"}, "rule_texts": {"": "  "}})
    assert dirty["severity"] == {} and dirty["rule_texts"] == {}


def test_prompt_placeholder_removed_rules_and_custom_rules():
    """Промт собирается через плейсхолдер: выключенный кусок вырезан, свои правила добавлены."""
    prompt = nsc.read_agent_prompt("locations", "default")
    assert "{{MECHANICS}}" in prompt
    filled = nsc.apply_mechanics(prompt, "locations")
    assert "{{MECHANICS}}" not in filled
    assert "ПРОВЕРЬ" in filled and "СВЕРКА КАДРОВ МЕЖДУ СОБОЙ" in filled

    ignored = nsc.apply_mechanics(prompt, "locations", {"severity": {"check_1": "ignore"}})
    rule = next(item["rule"] for item in nsc.mechanics_for("locations") if item["id"] == "check_1")
    assert rule not in ignored
    assert rule in filled

    custom = nsc.apply_mechanics(
        prompt,
        "locations",
        {"custom_mechanics": [{"title": "Свет", "rule": "Свет: один источник, без двойных теней."}]},
    )
    assert "СВОИ ПРАВИЛА ВЛАДЕЛЬЦА" in custom
    assert "Свет: один источник, без двойных теней." in custom

    # Старый промт без плейсхолдера не теряет правила: блок дописывается в конец.
    legacy = nsc.apply_mechanics("старый промт {{UNITS}}", "locations")
    assert legacy.startswith("старый промт {{UNITS}}") and "ПРОВЕРЬ" in legacy


def test_custom_rules_cleaning_and_limit():
    """Свои правила: мусор отбрасывается, id нормальные, больше лимита не принимаем."""
    cleaned = nsc.normalize_settings(
        {
            "custom_mechanics": [
                {"title": "  ", "rule": "нет названия"},
                {"title": "Свет", "rule": "правило", "severity": "wat"},
                {"title": "Камера", "rule": "правило 2", "id": "custom_camera"},
            ]
        }
    )["custom_mechanics"]
    assert [item["title"] for item in cleaned] == ["Свет", "Камера"]
    assert cleaned[0]["severity"] == "critical"
    assert cleaned[1]["id"] == "custom_camera"
    assert nsc.normalize_settings({"custom_mechanics": "мусор"})["custom_mechanics"] == []


def test_save_agent_prompt_requires_units_placeholder(tmp_path, monkeypatch):
    """Правка правил из UI: пустой промт и промт без {{UNITS}} не сохраняются."""
    monkeypatch.setattr(nsc, "PROMPTS_ROOT", tmp_path)
    with pytest.raises(ValueError):
        nsc.save_agent_prompt("frames", "default", "   ")
    with pytest.raises(ValueError):
        nsc.save_agent_prompt("frames", "default", "правила без плейсхолдера")
    saved = nsc.save_agent_prompt("frames", "default", "правила {{UNITS}} и {{REFS}}")
    assert saved["size"] > 0
    assert nsc.read_agent_prompt("frames") == "правила {{UNITS}} и {{REFS}}\n"


async def test_write_settings_merges_into_project_meta():
    project_id = await _make_project()
    async with session_scope() as session:
        project = await session.get(Project, project_id)
        assert nsc.get_settings(project, "heroes") == nsc.normalize_settings(None)
        nsc.write_settings(project, "heroes", {"mode": "auto", "max_cycles": 9})
        await session.commit()

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        settings = nsc.get_settings(project, "heroes")
        assert settings["mode"] == "auto"
        assert settings["max_cycles"] == nsc.MAX_CYCLES
        # Чужая нода не задетa: настройки у каждого scope свои.
        assert nsc.get_settings(project, "locations")["mode"] == "notify"


# ------------------------------------------------------- группировка по бюджету


def test_group_units_by_image_budget():
    units = [nsc.Unit(key=f"u{i}", title="", images=[Path(f"{i}.png")]) for i in range(10)]
    groups = nsc._group_units(units)
    assert [len(group) for group in groups] == [nsc.MAX_IMAGES, 2]

    rich = [nsc.Unit(key=f"r{i}", title="", images=[Path("a.png"), Path("b.png")]) for i in range(4)]
    rich.append(nsc.Unit(key="one", title="", images=[Path("c.png")]))
    assert [len(group) for group in nsc._group_units(rich)] == [4, 1]


def test_group_units_by_text_budget():
    heavy = nsc.MAX_TEXT_PER_REQUEST // 2 + 100
    units = [
        nsc.Unit(key="a", title="", card="x" * heavy),
        nsc.Unit(key="b", title="", card="y" * heavy),
    ]
    assert [len(group) for group in nsc._group_units(units)] == [1, 1]


# ------------------------------------------------------------ сбор единиц


async def test_collect_locations_maps_entity_and_artifact():
    async with session_scope() as session:
        project = Project(slug=f"map-loc-{uuid.uuid4().hex[:8]}", topic="t", status=ProjectStatus.new, meta={})
        session.add(project)
        await session.flush()
        session.add(
            Entity(
                project_id=project.id,
                type="background",
                code="f16",
                name="Площадка",
                attrs={
                    "background_plan_version": 2,
                    "место": "Космопорт",
                    "описание": "открытая площадка с доком",
                    "виды": [{"id": "v1", "камера": "сверху"}],
                },
            )
        )
        image = _png(project.data_dir / "backgrounds" / "topdown" / "f16.png")
        session.add(
            Artifact(
                project_id=project.id,
                kind=ArtifactKind.location_reference,
                uuid=uuid.uuid4().hex,
                path=str(image),
                meta={"location_code": "f16", "prompt": "промт локации"},
            )
        )
        await session.commit()
        units = await nsc.list_units(session, project, "locations")

    assert [unit.key for unit in units] == ["loc:f16"]
    assert units[0].images == [image]
    assert "Космопорт" in units[0].title
    assert "промт локации" in units[0].prompt
    assert units[0].missing is False


async def test_collect_locations_includes_local_ui_card():
    async with session_scope() as session:
        project = Project(
            slug=f"local-loc-{uuid.uuid4().hex[:8]}",
            topic="t",
            status=ProjectStatus.new,
            meta={"location_local_cards": {"local_abc": {
                "name": "Локальная комната",
                "description": "комната с окном",
                "prompt": "complete room reference",
                "location_id": "location-node-abc",
                "source_key": "local-ui-card",
            }}},
        )
        session.add(project)
        await session.flush()
        image = _png(project.data_dir / "backgrounds" / "topdown" / "local_abc.png")
        session.add(Artifact(
            project_id=project.id,
            kind=ArtifactKind.location_reference,
            uuid=uuid.uuid4().hex,
            path=str(image),
            meta={"location_code": "local_abc", "prompt": "complete room reference"},
        ))
        await session.commit()
        units = await nsc.list_units(session, project, "locations")

    assert [unit.key for unit in units] == ["loc:local_abc"]
    assert units[0].images == [image]
    assert units[0].prompt == "complete room reference"
    assert "Локальная комната" in units[0].card


async def test_collect_backgrounds_maps_sheet_and_reference():
    async with session_scope() as session:
        project = Project(slug=f"map-bg-{uuid.uuid4().hex[:8]}", topic="t", status=ProjectStatus.new, meta={})
        session.add(project)
        await session.flush()
        session.add(
            Entity(
                project_id=project.id,
                type="background",
                code="f22",
                name="Фон",
                attrs={"background_plan_version": 2, "место": "Ангар", "описание": "ангар"},
            )
        )
        sheet = _png(project.data_dir / "backgrounds" / "f22.png")
        ref = _png(project.data_dir / "backgrounds" / "topdown" / "f22.png")
        session.add(
            Artifact(
                project_id=project.id,
                kind=ArtifactKind.background_reference,
                uuid=uuid.uuid4().hex,
                path=str(sheet),
                meta={"background": "f22", "location_code": "f22", "prompt": "промт фона"},
            )
        )
        session.add(
            Artifact(
                project_id=project.id,
                kind=ArtifactKind.location_reference,
                uuid=uuid.uuid4().hex,
                path=str(ref),
                meta={"location_code": "f22"},
            )
        )
        await session.commit()
        units = await nsc.list_units(session, project, "backgrounds")

    assert [unit.key for unit in units] == ["bg:f22"]
    assert units[0].images == [sheet, ref]
    assert units[0].image_roles == [
        "лист фона (сетка 2×2, четыре ракурса)",
        "референс локации (каноническая карточка)",
    ]


# --------------------------------------------------------- ответ агента


def test_contract_parses_fake_agent_json():
    assert NODE_SHEET_CHECK.name == "vp.node_sheet_check.v1"
    reply = json.dumps(
        {
            "cells": [
                {"unit": "loc:f16", "verdict": "pass", "score": 0.9, "prompt_match": True},
                {
                    "unit": "loc:f17",
                    "verdict": "fail",
                    "prompt_match": False,
                    "problems": ["кадр 1 vs кадр 2: дверь зеркальна"],
                    "regen_prompt": "  новый промт  ",
                },
            ],
            "summary": "итог",
        },
        ensure_ascii=False,
    )
    report = NODE_SHEET_CHECK.parse(reply).payload
    assert [cell.unit for cell in report.cells] == ["loc:f16", "loc:f17"]
    assert report.cells[1].regen_prompt == "новый промт"


async def test_check_group_maps_fake_agent_reply(tmp_path, monkeypatch):
    units = [_unit(tmp_path, "loc:f16", "a.png"), _unit(tmp_path, "loc:f17", "b.png")]

    async def fake_ask(project_id, prompt, files):
        assert "PROMPT" in prompt and "loc:f16" in prompt
        return (
            NodeCheckReport(
                cells=[
                    NodeCheckCell(unit="loc:f16", verdict="pass", score=0.8),
                    NodeCheckCell(
                        unit="loc:f17",
                        verdict="fail",
                        prompt_match=False,
                        problems=["кадр 1 vs кадр 2: предмет должен уйти за камеру"],
                        regen_prompt="исправь промт",
                    ),
                    # Клетка по единице, которой не было в запросе: должна быть проигнорирована.
                    NodeCheckCell(unit="loc:f99", verdict="pass"),
                ],
                summary="итог",
            ),
            "test-route",
        )

    monkeypatch.setattr(nsc, "_ask", fake_ask)
    entries, start_no, summary, route = await nsc._check_group(
        7, "PROMPT {{UNITS}} {{REFS}}", units, 1, tmp_path / "cache"
    )

    assert set(entries) == {"loc:f16", "loc:f17"}
    assert entries["loc:f16"]["verdict"] == "pass"
    assert entries["loc:f16"]["regen_prompt"] is None
    assert entries["loc:f17"]["verdict"] == "fail"
    assert entries["loc:f17"]["regen_prompt"] == "исправь промт"
    assert entries["loc:f17"]["cycle"] == 1
    assert start_no == 3  # два вложения пронумерованы 1 и 2
    assert summary == "итог"
    assert route == "test-route"


# --------------------------------------------------------- циклы auto


def _auto_meta(max_cycles: int = 2, *, auto_check: bool = False) -> dict:
    return {
        "node_checks": {
            "locations": {
                "settings": {
                    "mode": "auto",
                    "auto_check": auto_check,
                    "max_cycles": max_cycles,
                    "agent": "default",
                }
            }
        }
    }


async def test_auto_mode_regenerates_and_rechecks_until_pass(tmp_path, monkeypatch):
    project_id = await _make_project(_auto_meta(max_cycles=2))
    unit = _unit(tmp_path, "loc:f16", "a.png", card="паспорт")
    new_image = _png(tmp_path / "regen-1.png", "red")
    regen_calls: list[tuple[str, str | None]] = []
    checks = {"n": 0}

    async def fake_list_units(session, project, scope, unit_keys=None):
        return [unit]

    async def fake_ask(project_id_, prompt, files):
        checks["n"] += 1
        if checks["n"] == 1:
            return (
                NodeCheckReport(
                    cells=[
                        NodeCheckCell(
                            unit="loc:f16",
                            verdict="fail",
                            problems=["кадр 1 vs кадр 2: фон не тот"],
                            regen_prompt="промт v2",
                        )
                    ]
                ),
                "route",
            )
        return NodeCheckReport(cells=[NodeCheckCell(unit="loc:f16", verdict="pass", score=0.9)]), "route"

    async def fake_regen(project_id_, scope, unit_key, regen_prompt):
        regen_calls.append((unit_key, regen_prompt))
        return new_image

    monkeypatch.setattr(nsc, "list_units", fake_list_units)
    monkeypatch.setattr(nsc, "read_agent_prompt", lambda scope, agent="default": "PROMPT {{UNITS}} {{REFS}}")
    monkeypatch.setattr(nsc, "_ask", fake_ask)
    monkeypatch.setattr(nsc, "_load_regen", lambda: fake_regen)

    original_ask = nsc._ask

    async def scored_ask(*args, **kwargs):
        report, route = await original_ask(*args, **kwargs)
        for cell in report.cells:
            cell.mechanic_scores = [
                __import__("app.contracts.node_sheet_check", fromlist=["MechanicScore"]).MechanicScore(
                    id=m["id"], score=90 if cell.verdict == "pass" else 30, reason="test evidence")
                for m in nsc.mechanics_for("locations") if m["enabled"]
            ]
        return report, route

    monkeypatch.setattr(nsc, "_ask", scored_ask)
    await nsc._run(project_id, "locations", None, "default")

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        state = nsc.read_scope_state(project, "locations")
    job = state["job"]
    unit_state = state["units"]["loc:f16"]

    assert job["status"] == "done"
    assert job["mode"] == "auto"
    assert job["cycle"] == 2 and job["cycle_of"] == 2
    assert job["units_done"] == 1 and job["units_total"] == 1
    assert regen_calls == [("loc:f16", "промт v2")]
    assert checks["n"] == 2  # первичная проверка + перепроверка одной карточки
    assert [entry["cycle"] for entry in unit_state["history"]] == [1, 2]
    assert [entry["verdict"] for entry in unit_state["history"]] == ["fail", "pass"]
    assert unit_state["verdict"] == "pass"
    assert unit_state["regen_prompt_used"] == "промт v2"
    assert unit_state["regen_round"] == 1


async def test_auto_mode_without_regen_module_degrades_to_notify(tmp_path, monkeypatch):
    project_id = await _make_project(_auto_meta(max_cycles=3))
    unit = _unit(tmp_path)
    checks = {"n": 0}

    async def fake_ask(project_id_, prompt, files):
        checks["n"] += 1
        return (
            NodeCheckReport(
                cells=[
                    NodeCheckCell(unit="loc:f16", verdict="fail", problems=["брак"], regen_prompt="промт v2")
                ]
            ),
            "route",
        )

    def no_regen():
        raise ImportError("app.services.node_check_regen ещё не готов")

    monkeypatch.setattr(nsc, "list_units", AsyncMock(return_value=[unit]))
    monkeypatch.setattr(nsc, "read_agent_prompt", lambda scope, agent="default": "PROMPT {{UNITS}} {{REFS}}")
    monkeypatch.setattr(nsc, "_ask", fake_ask)
    monkeypatch.setattr(nsc, "_load_regen", no_regen)

    original_ask = nsc._ask

    async def scored_ask(*args, **kwargs):
        report, route = await original_ask(*args, **kwargs)
        for cell in report.cells:
            cell.mechanic_scores = [
                __import__("app.contracts.node_sheet_check", fromlist=["MechanicScore"]).MechanicScore(
                    id=m["id"], score=90 if cell.verdict == "pass" else 30, reason="test evidence")
                for m in nsc.mechanics_for("locations") if m["enabled"]
            ]
        return report, route

    monkeypatch.setattr(nsc, "_ask", scored_ask)
    await nsc._run(project_id, "locations", None, "default")

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        state = nsc.read_scope_state(project, "locations")
    job = state["job"]
    unit_state = state["units"]["loc:f16"]

    # Прогон не падает: проверка состоялась, цикл остаётся в notify.
    assert job["status"] == "done"
    assert job["mode"] == "notify"
    assert job["error"] == "регенерация недоступна"
    assert checks["n"] == 1
    assert [entry["cycle"] for entry in unit_state["history"]] == [1]
    assert unit_state["verdict"] == "fail"


async def test_auto_mode_skips_regen_without_prompt(tmp_path, monkeypatch):
    project_id = await _make_project(_auto_meta(max_cycles=2))
    unit = _unit(tmp_path)
    regen_calls: list[str] = []

    async def fake_ask(project_id_, prompt, files):
        return (
            NodeCheckReport(cells=[NodeCheckCell(unit="loc:f16", verdict="fail", problems=["технический брак"])]),
            "route",
        )

    async def fake_regen(project_id_, scope, unit_key, regen_prompt):
        regen_calls.append(unit_key)
        return None

    monkeypatch.setattr(nsc, "list_units", AsyncMock(return_value=[unit]))
    monkeypatch.setattr(nsc, "read_agent_prompt", lambda scope, agent="default": "PROMPT {{UNITS}} {{REFS}}")
    monkeypatch.setattr(nsc, "_ask", fake_ask)
    monkeypatch.setattr(nsc, "_load_regen", lambda: fake_regen)

    original_ask = nsc._ask

    async def scored_ask(*args, **kwargs):
        report, route = await original_ask(*args, **kwargs)
        for cell in report.cells:
            cell.mechanic_scores = [
                __import__("app.contracts.node_sheet_check", fromlist=["MechanicScore"]).MechanicScore(
                    id=m["id"], score=90 if cell.verdict == "pass" else 30, reason="test evidence")
                for m in nsc.mechanics_for("locations") if m["enabled"]
            ]
        return report, route

    monkeypatch.setattr(nsc, "_ask", scored_ask)
    await nsc._run(project_id, "locations", None, "default")

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        state = nsc.read_scope_state(project, "locations")

    assert regen_calls == []
    assert state["job"]["status"] == "done"
    assert [entry["cycle"] for entry in state["units"]["loc:f16"]["history"]] == [1]


async def test_regen_failure_keeps_verdict_and_records_problem(tmp_path, monkeypatch):
    project_id = await _make_project(_auto_meta(max_cycles=2))
    unit = _unit(tmp_path)

    async def fake_ask(project_id_, prompt, files):
        return (
            NodeCheckReport(
                cells=[
                    NodeCheckCell(unit="loc:f16", verdict="fail", problems=["брак"], regen_prompt="промт v2")
                ]
            ),
            "route",
        )

    async def broken_regen(project_id_, scope, unit_key, regen_prompt):
        raise RuntimeError("провайдер лёг")

    monkeypatch.setattr(nsc, "list_units", AsyncMock(return_value=[unit]))
    monkeypatch.setattr(nsc, "read_agent_prompt", lambda scope, agent="default": "PROMPT {{UNITS}} {{REFS}}")
    monkeypatch.setattr(nsc, "_ask", fake_ask)
    monkeypatch.setattr(nsc, "_load_regen", lambda: broken_regen)

    original_ask = nsc._ask

    async def scored_ask(*args, **kwargs):
        report, route = await original_ask(*args, **kwargs)
        for cell in report.cells:
            cell.mechanic_scores = [
                __import__("app.contracts.node_sheet_check", fromlist=["MechanicScore"]).MechanicScore(
                    id=m["id"], score=90 if cell.verdict == "pass" else 30, reason="test evidence")
                for m in nsc.mechanics_for("locations") if m["enabled"]
            ]
        return report, route

    monkeypatch.setattr(nsc, "_ask", scored_ask)
    await nsc._run(project_id, "locations", None, "default")

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        state = nsc.read_scope_state(project, "locations")
    unit_state = state["units"]["loc:f16"]

    assert state["job"]["status"] == "done"
    assert state["job"]["action"] == "regen_failed" or state["job"]["last_action"].startswith("проверено")
    assert unit_state["verdict"] == "fail"
    assert any("перегенерация не удалась: провайдер лёг" in problem for problem in unit_state["problems"])


# ------------------------------------------------------- автозапуск


async def test_enqueue_auto_check_does_nothing_when_disabled(tmp_path, monkeypatch):
    project_id = await _make_project({"node_checks": {"locations": {"settings": {"auto_check": False}}}})
    spawned: list[str] = []
    monkeypatch.setattr(nsc, "spawn_check", lambda *args, **kwargs: spawned.append("spawn"))

    result = await nsc.enqueue_auto_check(project_id, "locations")

    assert result["started"] is False
    assert spawned == []


async def test_enqueue_auto_check_spawns_for_units_without_verdict(tmp_path, monkeypatch):
    project_id = await _make_project(
        {"node_checks": {"locations": {"settings": {"auto_check": True, "agent": "strict"}}}}
    )
    unit = _unit(tmp_path)
    spawned: dict = {}
    monkeypatch.setattr(nsc, "list_units", AsyncMock(return_value=[unit]))

    def fake_spawn(project_id_, scope, unit_keys, agent):
        spawned.update({"project_id": project_id_, "scope": scope, "unit_keys": unit_keys, "agent": agent})

    monkeypatch.setattr(nsc, "spawn_check", fake_spawn)

    result = await nsc.enqueue_auto_check(project_id, "locations")

    assert result["started"] is True
    assert result["unit_keys"] == ["loc:f16"]
    assert spawned["unit_keys"] == ["loc:f16"]
    assert spawned["agent"] == "strict"


async def test_enqueue_auto_check_limits_to_regenerated_unit(tmp_path, monkeypatch):
    """Перегенерация одной карточки проверяет только её, а не весь лист."""
    unit_a = _unit(tmp_path, key="loc:f16", image="a.png")
    unit_b = _unit(tmp_path, key="loc:f17", image="b.png")
    project_id = await _make_project({"node_checks": {"locations": {"settings": {"auto_check": True}}}})
    spawned: dict = {}

    def fake_spawn(project_id_, scope, unit_keys, agent):
        spawned.update({"unit_keys": unit_keys})

    monkeypatch.setattr(nsc, "list_units", AsyncMock(return_value=[unit_a, unit_b]))
    monkeypatch.setattr(nsc, "spawn_check", fake_spawn)

    result = await nsc.enqueue_auto_check(project_id, "locations", unit_keys=["loc:f17"])

    assert result["started"] is True
    assert spawned["unit_keys"] == ["loc:f17"]


async def test_auto_check_when_ready_waits_for_commit(tmp_path, monkeypatch):
    """Хук после генерации повторяет запуск, пока картинка не станет видимой."""
    project_id = await _make_project({"node_checks": {"locations": {"settings": {"auto_check": True}}}})
    calls: list[list[str] | None] = []

    async def fake_enqueue(pid, scope, unit_keys=None):  # noqa: ANN001
        calls.append(unit_keys)
        if len(calls) == 1:
            return {"started": False, "reason": "новых картинок нет"}
        return {"started": True, "unit_keys": unit_keys}

    monkeypatch.setattr(nsc, "enqueue_auto_check", fake_enqueue)

    result = await nsc._auto_check_when_ready(project_id, "locations", "loc:f16")

    assert result["started"] is True
    assert len(calls) == 2
    assert calls[0] == ["loc:f16"]


async def test_collect_frames_builds_units_from_scene_images(tmp_path, monkeypatch):
    """Нода «Картинки»: единица — картинка кадра, ключ frame:<номер>."""
    from app.models import Frame

    project_id = await _make_project()
    img = _png(tmp_path / "frame_001.png")
    async with session_scope() as session:
        project = await session.get(Project, project_id)
        frame = Frame(
            project_id=project_id,
            number=1,
            voiceover_text="текст",
            image_prompt="промт кадра",
            attrs={},
        )
        session.add(frame)
        await session.flush()
        session.add(
            Artifact(
                project_id=project_id,
                frame_id=frame.id,
                kind=ArtifactKind.scene_image,
                uuid=uuid.uuid4().hex,
                path=str(img),
                meta={"shot": 1},
            )
        )
        await session.commit()
        units = await nsc.collect_frames(session, project)

    assert [u.key for u in units] == ["frame:1"]
    assert units[0].prompt == "промт кадра"
    assert units[0].images and units[0].images[0].name == "frame_001.png"
    assert units[0].missing is False


async def test_enqueue_auto_check_ignores_already_checked_units(tmp_path, monkeypatch):
    unit = _unit(tmp_path)
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    project_id = await _make_project(
        {
            "node_checks": {
                "locations": {
                    "settings": {"auto_check": True},
                    "units": {"loc:f16": {"verdict": "pass", "checked_at": future}},
                }
            }
        }
    )
    spawned: list[str] = []
    monkeypatch.setattr(nsc, "list_units", AsyncMock(return_value=[unit]))
    monkeypatch.setattr(nsc, "spawn_check", lambda *args, **kwargs: spawned.append("spawn"))

    result = await nsc.enqueue_auto_check(project_id, "locations")

    assert result["started"] is False
    assert spawned == []


# ------------------------------------------------------------- payload


async def test_payload_keeps_old_fields_and_adds_settings_and_history(tmp_path, monkeypatch):
    project_id = await _make_project(
        {"node_checks": {"heroes": {"settings": {"mode": "auto", "max_cycles": 4}}}}
    )
    unit = _unit(tmp_path, "hero:c01")
    monkeypatch.setattr(nsc, "list_units", AsyncMock(return_value=[unit]))
    monkeypatch.setattr(nsc, "list_agents", lambda scope: ["default"])

    history = [{"cycle": 1, "verdict": "fail", "score": 0.2, "problems": ["брак"], "regen_prompt": "p", "checked_at": "t"}]
    async with session_scope() as session:
        project = await session.get(Project, project_id)
        nsc._write_scope(
            project,
            "heroes",
            units={"hero:c01": {"verdict": "fail", "score": 0.2, "problems": ["брак"], "history": history}},
            job={"status": "idle"},
        )
        await session.commit()
        payload = await nsc.get_payload(session, project, "heroes")

    assert payload["settings"]["mode"] == "auto"
    assert payload["settings"]["max_cycles"] == 4
    old_keys = {"key", "title", "image_url", "images", "missing", "verdict", "score", "prompt_match",
                "problems", "regen_prompt", "checked_at"}
    assert old_keys <= set(payload["units"][0])
    assert payload["units"][0]["history"] == history
    assert payload["job"]["status"] == "idle"
