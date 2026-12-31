"""Locations own their canonical PNG artifacts independently of rendered backgrounds."""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.models import Artifact, ArtifactKind


async def record_location_artifact(
    session: Any,
    project: Any,
    *,
    code: str,
    path: Path,
    extra: dict[str, Any] | None = None,
) -> None:
    """Record only location_reference; background writers/resets do not own it."""
    metadata = dict(extra or {})
    metadata.update(location=code, source="plan_cinema.locations", owner_node_type="locations",
                    purpose="canonical_location_topdown_sample")
    try:
        metadata["mtime"] = int(path.stat().st_mtime)
    except OSError:
        pass
    existing = (await session.execute(select(Artifact).where(
        Artifact.project_id == project.id, Artifact.kind == ArtifactKind.location_reference,
    ))).scalars().all()
    for artifact in existing:
        if (artifact.meta or {}).get("location") == code or artifact.path == str(path):
            artifact.path = str(path)
            artifact.meta = {**(artifact.meta or {}), **metadata}
            return
    session.add(Artifact(project_id=project.id, kind=ArtifactKind.location_reference,
                         uuid=uuid.uuid4().hex, path=str(path), storage_key="", meta=metadata))
