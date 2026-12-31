"""Normalize explicit full-location declarations, never infer image contents."""
import re

from app.services.plan_cinema.location_prompt_view import canonical_orientations
from app.services.plan_cinema.location_reference_policy import (
    LOCATION_REFERENCE_CONTRACT,
    LOCATION_REFERENCE_INSTRUCTION,
    LOCATION_REFERENCE_LAYOUT,
)

# Import compatibility only; there is no separate legacy fallback policy.
TWO_VIEW_INSTRUCTION = LOCATION_REFERENCE_INSTRUCTION


def declared_reference(info):
    prompt = str(info.get('prompt') or '')
    # Negative instructions ("not clay") do not declare an old clay artifact.
    positive = re.sub(r'\b(?:not|no|never)\s+(?:a\s+)?(?:top[- ]down(?:\s+plan)?|clay|untextured|2\s*[x×]\s*2)\b', '', prompt, flags=re.IGNORECASE)
    old = re.search(r'\b(?:clay|untextured|geometry[- ]only|top[- ]down\s+(?:layout\s+)?plan|2\s*[x×]\s*2)\b', positive, re.IGNORECASE)
    if old:
        return {**info, 'ready': False}
    explicit = (info.get('layout') == LOCATION_REFERENCE_LAYOUT
                or info.get('reference_contract') == LOCATION_REFERENCE_CONTRACT)
    two = re.search(r'\b(?:exactly\s+)?two\s+(?:(?:(?:horizontal|opposite|perspective)|\d+\s*:\s*\d+)\s+)*(?:frames|views|viewpoints)\b', prompt, re.IGNORECASE)
    opposite = re.search(r'\bopposite\s+(?:perspective\s+)?(?:views|viewpoints)\b|\b180\s*(?:degrees|°)', prompt, re.IGNORECASE)
    complete = re.search(r'\bexactly\s+two\b|\bperspective\s+(?:views|frames)\b|\bupper\b.*\blower\b', prompt, re.IGNORECASE | re.DOTALL)
    if not explicit and not (two and opposite and complete):
        return info
    result = {**info, 'reference_contract': LOCATION_REFERENCE_CONTRACT,
              'layout': LOCATION_REFERENCE_LAYOUT, 'instruction': LOCATION_REFERENCE_INSTRUCTION}
    orientations = canonical_orientations(result)
    if orientations:
        result['view_orientations'] = orientations
    return result
