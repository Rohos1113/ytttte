"""Supplemental video instructions for semantic text requests only."""
from __future__ import annotations

from typing import Any

from app.services import prompt_library
from app.services.tenant import current_tenant, tenant_scope

CATEGORIES = frozenset({"characters", "locations", "items"})


def _read_style_choice(project: Any, category: str, name: str) -> str:
    """Прочитать текст выбранного промта стиля (excel_gpt/<name>)."""
    name = str(name or "").strip()
    if name.endswith(".md"):
        name = name[:-3]
    if not name:
        return ""
    if not prompt_library.is_valid_prompt_name(name):
        raise ValueError(f"Некорректное имя промпта стиля: {category} ({name})")
    text = prompt_library.read_prompt("excel_gpt", name).strip()
    if not text:
        raise ValueError(f"Пустой промпт стиля: {category} ({name})")
    return text


def image_style_prompt(project: Any, category: str) -> tuple[str, str, str]:
    """(имя, текст, источник) промта стиля для ГЕНЕРАЦИИ КАРТИНОК.

    Пользователь выбирает стиль в меню «Видео-стиль» (``meta.video_style_prompts``).
    Для текстовых нод он прикладывается через ``append_video_style_prompts``;
    генератор картинок тоже обязан учитывать выбранный стиль, иначе получается
    «стиль в настройках один, а на картинках другой» (P7: Warhammer-стиль
    выбирался в меню и попадал в изображения; P12: выбран аниме-стиль, а
    персонажи рисовались дефолтным Warhammer).

    Порядок: стиль своей категории → общий (``general``) → стиль «Персонажи»
    как общий визуальный стиль проекта. Для персонажей это ровно
    ``characters`` → ``general``.
    """
    if category not in CATEGORIES:
        return "", "", ""
    meta = getattr(project, "meta", None)
    choices = meta.get("video_style_prompts") if isinstance(meta, dict) else None
    if not isinstance(choices, dict):
        return "", "", ""
    keys = [category, "general"]
    if category != "characters":
        keys.append("characters")
    tenant_id = getattr(project, "tenant_id", None)
    with tenant_scope(str(tenant_id) if tenant_id else current_tenant()):
        for key in keys:
            choice = choices.get(key)
            if not isinstance(choice, dict) or choice.get("step") != "excel_gpt":
                continue
            name = str(choice.get("name") or "").strip()
            if not name:
                continue
            text = _read_style_choice(project, key, name)
            if text:
                if name.endswith(".md"):
                    name = name[:-3]
                return name, text, f"video_style:{key}"
    return "", "", ""


def append_image_style_prompt(project: Any, master: str, category: str) -> str:
    """Дописать выбранный стиль проекта к запросу, из которого рождается промт картинки."""
    name, text, source = image_style_prompt(project, category)
    if not text:
        return master
    return master + f"\n\n### Визуальный стиль проекта ({category}, {name}, {source})\n{text}"


def append_video_style_prompts(project: Any, master: str, category: str) -> str:
    """Keep the task master intact, then append general and category instructions.

    Call only when assembling a corresponding semantic LLM request. Image
    generation and generic prompt-library reads must never call this helper.
    """
    if category not in CATEGORIES:
        return master
    meta = getattr(project, "meta", None)
    choices = meta.get("video_style_prompts") if isinstance(meta, dict) else None
    if not isinstance(choices, dict):
        return master
    additions = []
    tenant_id = getattr(project, "tenant_id", None)
    with tenant_scope(str(tenant_id) if tenant_id else current_tenant()):
        for key in ("general", category):
            choice = choices.get(key)
            if choice is None or choice == "":
                continue
            if not isinstance(choice, dict) or choice.get("step") != "excel_gpt":
                raise ValueError(f"Некорректный выбор промпта стиля: {key}")
            name = str(choice.get("name") or "").strip()
            if not name:
                continue
            if name.endswith(".md"):
                name = name[:-3]
            if not prompt_library.is_valid_prompt_name(name):
                raise ValueError(f"Некорректное имя промпта стиля: {key}")
            text = prompt_library.read_prompt("excel_gpt", name).strip()
            if not text:
                raise ValueError(f"Пустой промпт стиля: {key} ({name})")
            additions.append(f"### Дополнительные инструкции: {key}\n{text}")
    return master + ("\n\n" + "\n\n".join(additions) if additions else "")
