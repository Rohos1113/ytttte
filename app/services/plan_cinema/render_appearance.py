"""Text-owned appearance for background cameras; an image supplies geometry only.

Accepted camera descriptions/passports remain unchanged. This block is composed
once per sheet (or once per single view), never used for the clay location image.
"""
from __future__ import annotations

from typing import Any

APPEARANCE_CONTRACT = "geometry_reference_text_appearance_v1"
APPEARANCE_HEADING = "INDEPENDENT MATERIAL AND LIGHT SPECIFICATION"

_APPEARANCE_RULES = (
    APPEARANCE_HEADING + " — TEXT IS AUTHORITATIVE, NOT THE REFERENCE IMAGE:\n"
    "The reference is the geometry and approved look of THIS set: keep its architecture, object "
    "identities, counts, proportions, materials, colours and fixed positions. Do not invent, "
    "recolour, restyle, add or remove anything; only the camera and an explicitly required "
    "state/light may differ.\n"
    "Every named surface gets its own convincing material at this camera distance — varied wood "
    "grain and joints, naturally uneven plaster, metal with its specified finish and weight, cloth "
    "with gravity folds and weave, thin matte paper, described stone/concrete/ceramic/glass. No "
    "shared neutral fill, no flat blockout, no procedural grain, no artificial outlines, no gloss or "
    "smoothing. Honour the STYLE in surface depiction only; a photographic style must read as a real "
    "full-size set, not a miniature or game render.\n"
    "Light comes from the accepted time/light and the sources described in THIS view: believable "
    "falloff, bounced light, readable half-shadows. Do not copy studio-flat reference lighting, "
    "impose daylight on a night scene, or add invented beams, haze, glow or grading.\n"
    "The location text below gives material/colour/light facts only. It never overrides the "
    "accepted camera, crop, layout, occlusion or prop exclusions: show only what that camera sees, "
    "do not reveal other rooms or move furniture to illustrate the inventory.\n"
)


def background_appearance_block(attrs: dict[str, Any], *, skip_text: str = "") -> str:
    """Material/light facts for the sheet, without printing the same passport twice.

    The accepted card already carries the passport prose; feeding the EN card AND its
    Russian ``описание`` AND the sheet card again tripled the prompt (live 2026-11-29:
    16k characters per background) without adding a single new fact.
    """
    source = str(attrs.get("appearance_source_prompt") or attrs.get("промт") or attrs.get("prompt") or "").strip()
    skip = " ".join(skip_text.split())
    if skip and " ".join(source.split()) == skip:
        source = ""
    facts = []
    if source:
        facts.append("ACCEPTED LOCATION MATERIAL / OBJECT TEXT (not an additional camera):\n" + source)
    for key, label in (("описание", "ACCEPTED LOCATION DESCRIPTION"),
                       ("свет", "ACCEPTED LIGHT SOURCES / STATE"), ("время", "ACCEPTED TIME")):
        # The Russian description is the same passport as the EN card above: keep it only
        # when no EN card is available, otherwise it is a duplicate of identical facts.
        if key == "описание" and source:
            continue
        value = str(attrs.get(key) or "").strip()
        if value:
            facts.append(label + ":\n" + value)
    return _APPEARANCE_RULES + ("\n" + "\n\n".join(facts) if facts else "")
