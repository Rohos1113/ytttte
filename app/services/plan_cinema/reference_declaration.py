"""Infer only explicit, integrity-checked reference declarations, never pixels."""
import re

TWO_VIEW_INSTRUCTION = (
    "ATTACHED IMAGE 1 IS THE COMPLETE FINISHED LOCATION: EXACTLY TWO OPPOSITE PERSPECTIVE VIEWS "
    "stacked vertically, upper and lower, of ONE physical set. It is NOT a top-down plan, "
    "not clay and not two different rooms. Keep its actual materials, colours, furniture identities, "
    "counts, walls, doors and fixed object positions. Use BOTH views to locate the same objects; "
    "render only the requested camera view, not the reference grid. A new camera must not mirror "
    "or redesign the room. Do not replace the reference surfaces or reinterpret them as placeholders."
)


def declared_reference(info):
    prompt = str(info.get('prompt') or '')
    two = re.search(r'EXACTLY\s+TWO\s+horizontal\s+frames', prompt, re.IGNORECASE)
    opposite = re.search(r'TWO\s+OPPOSITE\s+VIEWPOINTS', prompt, re.IGNORECASE)
    if two and opposite:
        return {**info, 'layout': 'two_views_9x16', 'instruction': TWO_VIEW_INSTRUCTION}
    return info
