"""Recover complete camera rows from a streamed JSON response."""
from __future__ import annotations

import json
from typing import Any


def extract_complete_camera_rows(text: str) -> list[dict[str, Any]]:
    """Decode complete objects in root ``{"шоты": [...]}``, stopping at a partial row."""
    if not isinstance(text, str):
        return []
    source = text.strip()
    if source.startswith("```"):
        lines = source.splitlines()
        if lines and lines[0].lstrip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        source = "\n".join(lines).strip()
    decoder = json.JSONDecoder()
    position = 0
    length = len(source)
    while position < length and source[position].isspace():
        position += 1
    if position >= length or source[position] != "{":
        return []
    position += 1
    while position < length and source[position].isspace():
        position += 1
    try:
        key, position = decoder.raw_decode(source, position)
    except json.JSONDecodeError:
        return []
    if key != "шоты":
        return []
    while position < length and source[position].isspace():
        position += 1
    if position >= length or source[position] != ":":
        return []
    position += 1
    while position < length and source[position].isspace():
        position += 1
    if position >= length or source[position] != "[":
        return []
    position += 1
    rows: list[dict[str, Any]] = []
    expecting_row = True
    while position < length:
        while position < length and source[position].isspace():
            position += 1
        if position >= length or source[position] == "]":
            break
        if not expecting_row:
            if source[position] != ",":
                break
            position += 1
            while position < length and source[position].isspace():
                position += 1
        try:
            value, end = decoder.raw_decode(source, position)
        except json.JSONDecodeError:
            break
        if not isinstance(value, dict):
            break
        rows.append(dict(value))
        position = end
        expecting_row = False
    return rows
