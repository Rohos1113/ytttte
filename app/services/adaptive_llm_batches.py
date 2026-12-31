"""LLM batching: recursively halve rejected batches down to one item."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TypeVar

T = TypeVar("T")

def next_split_level(level: int) -> int:
    """Track subdivisions; callers must stop when their batch has one item."""
    return max(1, int(level)) * 2


def split_in_half(items: Sequence[T]) -> list[list[T]]:
    """Two almost-equal packs, order kept. One item → no split."""
    seq = list(items)
    if len(seq) <= 1:
        return [seq] if seq else []
    mid = (len(seq) + 1) // 2
    return [seq[:mid], seq[mid:]]
