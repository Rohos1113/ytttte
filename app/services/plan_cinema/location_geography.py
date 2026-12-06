"""Durable immutable location facts; extraction and explicit revision are caller-owned."""
from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any


class GeographyError(ValueError):
    """A geography snapshot cannot safely be loaded or initialized."""


def _validate_snapshot(value: Any) -> dict[str, Any]:
    if (
        not isinstance(value, dict)
        or set(value) != {"schema_version", "locations"}
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or not isinstance(value["locations"], dict)
    ):
        raise GeographyError("Invalid geography snapshot schema")
    for key, entry in value["locations"].items():
        if (
            not isinstance(key, str) or not key.strip() or key != key.strip()
            or not isinstance(entry, dict) or set(entry) != {"revision", "facts"}
            or type(entry["revision"]) is not int or entry["revision"] < 1
            or not isinstance(entry["facts"], str) or not entry["facts"].strip()
        ):
            raise GeographyError(f"Invalid geography location: {key!r}")
    return value


def _load(path: Path) -> dict[str, Any]:
    try:
        return _validate_snapshot(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise GeographyError(f"Cannot load frozen geography {path}: {exc}") from exc


def load_or_freeze_geography(
    path: Path, proposed_anchors: Mapping[str, str],
) -> dict[str, Any]:
    """Load an existing snapshot or atomically publish the first explicit facts.

    ``path`` is the JSON file, not a directory. Existing facts always win:
    changed proposals, new locations and missing locations never silently
    revise a snapshot. No LLM, inference, normalization or conflict guessing
    occurs here. A corrupt existing file fails closed and is never replaced.
    The caller must resolve conflicting proposals before the initial freeze.
    """
    path = Path(path)
    if path.exists():
        return _load(path)
    if not isinstance(proposed_anchors, Mapping):
        raise GeographyError("Proposed geography must be a location-to-facts mapping")
    snapshot = _validate_snapshot({
        "schema_version": 1,
        "locations": {
            key: {"revision": 1, "facts": facts}
            for key, facts in proposed_anchors.items()
        },
    })
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as stream:
            temp_path = Path(stream.name)
            stream.write(json.dumps(snapshot, ensure_ascii=False, sort_keys=True, indent=2))
            stream.flush()
            os.fsync(stream.fileno())
        try:
            # Same-directory hard link publishes complete bytes without ever
            # overwriting another initializer's frozen snapshot.
            os.link(temp_path, path)
        except FileExistsError:
            return _load(path)
        return snapshot
    except OSError as exc:
        raise GeographyError(f"Cannot freeze geography {path}: {exc}") from exc
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
