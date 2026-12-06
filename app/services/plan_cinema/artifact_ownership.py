"""Ownership of canonical location geometry is independent of rendered backgrounds."""
from pathlib import Path
from typing import Any


def is_location_reference(artifact: Any, project: Any) -> bool:
    kind = getattr(artifact.kind, "value", artifact.kind)
    if kind == "location_reference":
        return True
    meta = artifact.meta if isinstance(artifact.meta, dict) else {}
    if meta.get("owner_node_type") == "locations" or meta.get("purpose") == "canonical_location_topdown_sample":
        return True
    # Legacy canonical refs share background_reference and may have no owner.
    path = Path(str(artifact.path or "")).resolve()
    root = (Path(project.data_dir) / "backgrounds" / "topdown").resolve()
    return path.is_relative_to(root)
