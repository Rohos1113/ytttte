"""Semantic preparation of item references; image providers receive only the result."""
from __future__ import annotations

import re
from typing import Any

from app.services import prompt_library
from app.services.gpt_client import get_gpt_client
from app.services.video_style_prompts import append_image_style_prompt


def is_item_documentation(text: str) -> bool:
    return (
        bool(re.search(r"(?im)^#\s*(?:Индекс переработанных промтов|Reworked:)", text))
        or "{{BLOCK:" in text
        or "{{VAR:" in text
    )


def validate_item_master(text: str) -> str:
    """Old selections can point at migration indexes instead of executable masters."""
    if is_item_documentation(text):
        text = prompt_library.read_prompt("items", "default").strip()
    if not text or is_item_documentation(text):
        raise ValueError("items: выберите рабочий мастер-промпт вместо индекса/шаблона")
    return text


async def prepare_item_image_prompt(project: Any, request: str) -> str:
    request = append_image_style_prompt(project, request, "items")
    request += (
        "\n\nCreate the final image-generation prompt in English, one paragraph only. "
        "Apply the selected general/items visual style to this isolated object. "
        "Keep one object on a neutral background; do not add scenes, architecture, "
        "characters or text from the style reference. Return only the image prompt, "
        "without markdown, explanations or instructions to write another prompt."
    )
    result = str(await get_gpt_client().ask_fresh(request, project_id=project.id)).strip()
    if not result or is_item_documentation(result):
        raise ValueError("items: модель не вернула готовый промпт изображения")
    return result
