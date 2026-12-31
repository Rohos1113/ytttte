"""The single authoritative policy for full, coloured location references."""
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

LOCATION_REFERENCE_CONTRACT = "location_opposite_views_v1"
LOCATION_REFERENCE_LAYOUT = "two_views_9x16"
DEFAULT_VIEW_ORIENTATIONS = {"upper": "north", "lower": "south"}
LOCATION_REFERENCE_INSTRUCTION = (
    "ATTACHED IMAGE 1 is the whole original location reference, showing two opposite views of ONE fixed set. "
    "Use the whole image as supplied: do not crop out a panel, split it or substitute a previous shot. "
    "Preserve the actual colours, materials, textures, finishes, architecture, object identities, counts, "
    "proportions and fixed positions shown in it. The views describe the same physical location, not separate rooms. "
    "Keep object and cardinal relationships consistent; visibility follows the requested camera and genuine occlusion. "
    "Do not invent, move, mirror, duplicate or replace objects. The requested shot defines the camera and framing: "
    "do not copy the reference's stacked layout, borders or captions into a single-frame output."
)


def build_location_prompt(passport: Mapping[str, Any], card: str) -> str:
    """Create the full-reference request, using the passport for appearance AND geometry."""
    if not isinstance(passport, Mapping) or not passport:
        raise ValueError("Нужен полный паспорт локации")
    if not isinstance(card, str) or not card.strip():
        raise ValueError("Нужен принятый текст локации")
    prompt = (
        "Generate ONE complete location reference on a vertical 9:16 canvas. EXACTLY TWO horizontal frames "
        "stacked vertically: UPPER and LOWER, edge-to-edge with a thin divider and no outer margins or padding. "
        "Do not add a third view. Show TWO OPPOSITE VIEWPOINTS of ONE "
        "identical physical set, separated by exactly 180 degrees. "
        "UPPER: camera at the south end looking north. LOWER: camera at the north end looking south. "
        "Both cameras are at standing eye level, tilted 25–35 degrees downward, with natural perspective. "
        "Show the described location and its fixed furnishings with the visibility and occlusion of each camera. "
        "Preserve the SAME architecture, dimensions, door/window positions, object identities, counts, shapes, "
        "proportions and fixed cardinal positions in both views; change the viewpoint, not the set. "
        "Depict the real colours, materials, textures, finishes and source-specified light of the accepted passport. "
        "No global style or independent appearance override. Do not invent rooms, objects, decoration or surface "
        "treatments. The passport is the authoritative appearance AND geometry source, not merely an inventory. "
        "No people, action, added labels, compass letters, dimensions or captions. Preserve described physical "
        "inscriptions. Return the complete original two-view image, not a cropped panel.\n\n"
        "FULL ACCEPTED LOCATION PASSPORT — APPEARANCE AND GEOMETRY:\n"
        + json.dumps(dict(passport), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n\nACCEPTED CANONICAL LOCATION CONTENTS:\n" + card.strip()
    )
    if len(prompt) > 4900:
        raise ValueError(f"Промпт локации {len(prompt)} > 4900; ничего не обрезано")
    return prompt
