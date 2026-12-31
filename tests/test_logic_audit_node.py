# -*- coding: utf-8 -*-
"""Проверка логики: кодовая нода и отчёт; дочерние персонажи через родителя."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import excel_characters
from app.services.plan_cinema import nodes


def test_child_variant_gets_parent_ref_id():
    ents = [
        SimpleNamespace(code="c01", type="character", name="Мадара Учиха", sort_key=1,
                        attrs={"look": "доспех", "rules": "шаринган, Сусаноо"}),
        SimpleNamespace(code="c02", type="character", name="Мадара Учиха (раненый)", sort_key=2,
                        attrs={"look": "кровь на боку", "rules": "c01"}),
    ]
    chars = {c.id: c for c in excel_characters.characters_from_entities(ents)}
    assert chars["c01"].ref_ids == []
    assert chars["c02"].ref_ids == ["c01"]
    # Клон не должен получить референс как отдельный герой.
    ents.append(SimpleNamespace(code="c03", type="character", name="Северный клон Мадары", sort_key=3,
                                attrs={"look": "как Мадара", "rules": "клон"}))
    chars = {c.id: c for c in excel_characters.characters_from_entities(ents)}
    assert chars["c03"].ref_ids == []


def test_logic_audit_is_registered_code_only():
    specs = {spec.kind: spec for spec in nodes.plan_cinema_node_specs()}
    assert "logic_audit" in specs
    assert specs["logic_audit"].prompt_variant is None
    assert "logic_audit" in nodes.CODE_ONLY_KINDS
    assert nodes._HANDLERS["logic_audit"] is nodes._run_logic_audit


def test_logic_audit_report_detects_broken_child_items_and_root(monkeypatch, tmp_path):
    from app.services import vision_check_db

    project = SimpleNamespace(
        id=99,
        data_dir=tmp_path,
        meta={
            "canvas_graph": {
                "nodes": [
                    {"id": "n_excel_gpt_pk_intake"},
                    {"id": "n_excel_gpt_pk_cast_lf"},
                    {"id": "n_excel_gpt_pk_items_lf"},
                    {"id": "n_excel_gpt_pk_locations_lf"},
                    {"id": "n_excel_gpt_pk_logic_audit"},
                ]
            }
        },
    )
    logic = {
        "сцены": {
            "1": {
                "номер": 1,
                "сцена": "Глиняное тело поднимается на перекрёстке.",
                "событие": "Мадара в глиняном теле поднимается.",
                "место": "Перекрёсток Сибуи",
                "код_локации": "loc_perekrestok_sibui",
                "персонажи": ["c01", "c02"],
                "предметы": ["Колонна портика", "Меч Мадары"],
                "единицы": [
                    {"порядок": 1, "тип": "действие", "кто": "Мадара Учиха", "кто_код": "c01",
                     "фон_код": "loc_old_street", "предметы": ["Колонна портика", "Меч Мадары"],
                     "что_делает": "Мадара поднимается; рядом колонна и меч."}
                ],
                "нужно": {
                    "персонажи": [
                        {"код": "c01", "имя": "Мадара Учиха", "родитель": "", "что_изменилось": ""},
                        {"код": "c02", "имя": "Мадара Учиха (глиняное тело)", "родитель": "c01",
                         "что_изменилось": "глиняное тело"},
                    ],
                    "предметы": [
                        {"код": "p01", "название": "Колонна портика"},
                        {"код": "p02", "название": "Меч Мадары"},
                    ],
                    "места": [
                        {"код": "loc_perekrestok_sibui", "название": "Перекрёсток Сибуи"},
                        {"код": "loc_severnyy_prohod", "название": "Северный проход"},
                    ],
                },
            }
        }
    }
    cast = {
        "персонажи": [
            {"код": "c01", "имя": "Мадара Учиха", "родитель": "", "что_изменилось": "",
             "карточка": {"внешность": "доспех", "одежда": "доспех", "характер": "спокоен",
                          "правила": "шаринган, Сусаноо"}},
            {"код": "c02", "имя": "Мадара Учиха (глиняное тело)", "родитель": "c01",
             "что_изменилось": "глиняное тело",
             "карточка": {"внешность": "глина", "одежда": "глины", "характер": "формируется",
                          "правила": "c01"}},
        ]
    }
    items = {
        "предметы": [
            {"код": "p01", "название": "Колонна портика", "описание": "колонна из бетона"},
            {"код": "p02", "название": "Меч Мадары", "описание": "стальной меч"},
        ],
        "пропущено": [],
    }
    arts = {
        ("n_excel_gpt_pk_intake", "scene_logic.json"): logic,
        ("n_excel_gpt_pk_cast_lf", "cast.json"): cast,
        ("n_excel_gpt_pk_items_lf", "items.json"): items,
    }

    class FakeApply:
        def read_artifact(self, project, node_key, name):
            return arts.get((node_key, name))

        def save_artifact(self, project, node_key, name, payload):
            out = tmp_path / "excel_gpt_uploads" / node_key
            out.mkdir(parents=True, exist_ok=True)
            path = out / name
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return path

    async def fake_rows(session, project):
        return [
            {"id": "c01", "look": "доспех", "clothes": "доспех", "char": "спокоен",
             "rules": "шаринган, Сусаноо"},
            {"id": "c02", "look": "глина", "clothes": "глины", "char": "формируется",
             "rules": "c01"},
        ]

    monkeypatch.setattr(nodes, "_apply", lambda: FakeApply())
    monkeypatch.setattr(vision_check_db, "load_character_rows", fake_rows)

    class FakeSession:
        pass

    result = asyncio.run(nodes._run_logic_audit(FakeSession(), project, node_key="n_excel_gpt_pk_logic_audit"))
    report = json.loads((tmp_path / "excel_gpt_uploads" / "n_excel_gpt_pk_logic_audit" / "logic-audit-report.json").read_text(encoding="utf-8"))
    msgs = " | ".join(p["сообщение"] for p in report["проблемы"])
    assert result.gate_status == "fail"
    assert "не предмет" in msgs and "Колонн" in msgs
    assert "фон_код" in msgs
    assert "лишняя локация" in msgs
    assert "spatial-layout" in msgs  # локации ещё не построены — честное предупреждение
    assert (tmp_path / "reports" / "logic-audit-report.md").is_file()
    assert (tmp_path / "reports" / "logic-audit-report.html").is_file()
    assert report["счётчики"]["персонажи_дочерние"] == 1
