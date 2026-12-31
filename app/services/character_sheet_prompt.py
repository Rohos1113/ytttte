"""Shared presentation rules for character sheets, including reference variations."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.services.excel_characters import ExcelCharacter

SHEET_PRESENTATION = (
    "CHARACTER SHEET PRESENTATION (takes precedence over scene-style instructions): "
    "Preserve the selected sheet layout, view count, background and lighting for every character, "
    "including reference variations. Apply the visual style to the character's rendering, palette "
    "and materials only. Convey grandeur through silhouette, armor weight and facial detail. "
    "Do not import architecture, scenery, low-angle scene cameras, atmospheric beams or a ban "
    "on multiple turnaround views from a scene-style preset. All reference views belong on one sheet. "
    "The background must remain a uniform flat color without stains, splashes, blotches, smoke, "
    "haze, floating dust, texture overlays, vignette or projected shadows. Keep facial identity readable. "
    "Only depict wear, dirt, soot, corrosion, tattoos or blood explicitly listed in the character data, "
    "locally on the specified physical surface; never spread them across the face, background or sheet. "
    "Do not introduce random marks to express grimdark mood. Do not invent a wound location. "
    "Never print internal character IDs, source field labels or composition instructions on the image."
)


def sheet_request(text: str) -> str:
    """Give layout/presentation priority without changing the selected canvas ratio."""
    return text.rstrip() + "\n\n" + SHEET_PRESENTATION


def variation_brief(character: ExcelCharacter, characters: list[ExcelCharacter]) -> str:
    """Pass source identity and explicit changes separately to the same sheet builder."""
    refs = set(getattr(character, "ref_ids", []) or [])
    parents = [item for item in characters if item.id in refs]
    identity = "\n\n".join(item.brief_for_gpt() for item in parents)
    return (
        "REFERENCE VARIATION. The attached reference depicts the SAME character. "
        "Preserve its face, skull, age and body proportions except for explicitly listed changes. "
        "Use the selected avatar sheet layout and style, not the reference image's old layout. "
        "Generate the complete English image prompt, including the selected layout. "
        "Write no internal IDs or source labels on the image.\n\n"
        "Base character data (unchanged traits):\n" + identity
        + "\n\nExplicit changes (override only these traits):\n" + character.changes_text_en()
    )
