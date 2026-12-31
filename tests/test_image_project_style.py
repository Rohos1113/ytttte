"""Стиль проекта из меню «Видео-стиль» попадает в сборку промтов картинок.

Регрессия 21.12.2026: в P12 выбран аниме-промт стиля («Персонажи»), а hero
продолжал рисовать дефолтным Warhammer из P7-конфига — style-промт в промт
картинки не попадал. Теперь выбранный стиль важнее слота/дефолта.
"""
from __future__ import annotations

from types import SimpleNamespace

from app.orchestrator.steps import generate_hero as gh
from app.services import prompt_style_vars, video_style_prompts


def _project(**meta):
    return SimpleNamespace(
        id=12,
        topic="Тест",
        prompt_overrides={},
        meta=meta,
        tenant_id=None,
    )


def test_image_style_reads_selected_character_prompt(monkeypatch):
    project = _project(
        video_style_prompts={"characters": {"step": "excel_gpt", "name": "style_anime"}}
    )
    monkeypatch.setattr(
        video_style_prompts.prompt_library,
        "read_prompt",
        lambda step, name: "АНIME-СТИЛЬ" if (step, name) == ("excel_gpt", "style_anime") else "",
    )
    name, text, source = video_style_prompts.image_style_prompt(project, "characters")
    assert (name, text, source) == ("style_anime", "АНIME-СТИЛЬ", "video_style:characters")
    # Общий стиль проекта подхватывается и для предметов/локаций, если своей
    # категории не выбрано (в P12 выбран только стиль «Персонажи»).
    assert video_style_prompts.image_style_prompt(project, "items")[:2] == ("style_anime", "АНIME-СТИЛЬ")
    assert video_style_prompts.image_style_prompt(project, "locations")[:2] == ("style_anime", "АНIME-СТИЛЬ")
    req = video_style_prompts.append_image_style_prompt(project, "Describe a sword", "items")
    assert "АНIME-СТИЛЬ" in req and req.startswith("Describe a sword")


def test_image_style_prefers_own_category_over_characters(monkeypatch):
    project = _project(
        video_style_prompts={
            "characters": {"step": "excel_gpt", "name": "style_anime"},
            "items": {"step": "excel_gpt", "name": "style_items"},
        }
    )
    monkeypatch.setattr(
        video_style_prompts.prompt_library,
        "read_prompt",
        lambda step, name: {"style_anime": "АНИМЕ", "style_items": "ПРЕДМЕТЫ"}.get(name, ""),
    )
    assert video_style_prompts.image_style_prompt(project, "items")[:2] == ("style_items", "ПРЕДМЕТЫ")
    assert video_style_prompts.image_style_prompt(project, "locations")[:2] == ("style_anime", "АНИМЕ")


def test_hero_style_prefers_project_style_over_slot(monkeypatch):
    project = _project(
        video_style_prompts={"characters": {"step": "excel_gpt", "name": "style_anime"}}
    )
    monkeypatch.setattr(
        video_style_prompts.prompt_library,
        "read_prompt",
        lambda step, name: "Кадр японского сёнэн-аниме." if name == "style_anime" else "WARHAMMER",
    )
    monkeypatch.setattr(
        gh,
        "resolve_project_prompt_name",
        lambda *a, **k: "warhamer",
    )
    assert gh._read_hero_style(project) == "Кадр японского сёнэн-аниме."
    assert gh._hero_style_name(project) == "style_anime"


def test_hero_style_falls_back_to_slot_when_project_style_absent(monkeypatch):
    project = _project()
    monkeypatch.setattr(gh, "resolve_project_prompt_name", lambda *a, **k: "warhamer")
    monkeypatch.setattr("app.services.prompt_library.read_prompt", lambda step, name: "WARHAMMER")
    assert gh._read_hero_style(project) == "WARHAMMER"
    assert gh._hero_style_name(project) == "default"


def test_p7_hero_template_style_placeholders_are_resolved():
    template = (
        "Create a sheet.\n"
        "{{STYLE:background}} plain solid pure white background\n"
        "{{STYLE:lighting}}\n---\n{{STYLE:style}}"
    )
    out = prompt_style_vars.apply_style_vars(
        template, None, {}, "hero", "Персонажи_вариация_аватара_позиция"
    )
    assert "{{STYLE:" not in out
    assert "plain solid pure white background" in out
    assert "canvas aspect" not in out.lower()
    assert "Apply the selected character rendering style" in out


def test_p7_hero_aspect_style_var_removed():
    variables = prompt_style_vars.describe(
        None, {}, "hero", "Персонажи_вариация_аватара_позиция"
    )
    assert "aspect" not in {item["key"] for item in variables}
