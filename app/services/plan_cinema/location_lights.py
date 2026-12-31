"""One lighting/effects profile per physical location.

Profiles are keyed by the stable passport ``location_id`` and stored outside the
node upload folder so regenerating a prompt node does not silently orphan the
images already built from its previous output.  Every profile has a content
hash; downstream image nodes record that hash in their manifests, which makes
"current light" checkable instead of relying on a filename or a timestamp.

One profile per location is a product rule: there are no day/night or
before/after variants.  If scenes inside the location imply different light,
the prompt asks the model for one dominant, representative lighting setting.
"""
from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

PROFILES_FILENAME = "location-lights.json"
PROFILE_VERSION = 3
MAX_LIGHTING_CHARS = 1400
MAX_EFFECTS_CHARS = 1000
_PROFILE_KEYS = ("lighting", "effects")


class LocationLightError(RuntimeError):
    """A profile cannot be read, validated or written."""


def profiles_path(project: Any) -> Path:
    return Path(project.data_dir) / PROFILES_FILENAME


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _clean(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("ожидается строка")
    text = " ".join(value.split()).strip()
    return text


def compile_light_block(profile: Mapping[str, Any]) -> str:
    """Provider-ready additive block.  Code owns the framing, not the model."""
    lighting = _clean(profile.get("lighting")).rstrip(" .;")
    effects = _clean(profile.get("effects")).rstrip(" .;")
    effects_line = effects or "No additional atmospheric effects beyond the natural light of the location"
    return (
        "LIGHTING AND ATMOSPHERIC EFFECTS — authoritative override. "
        "BOLD CINEMATIC RELIGHTING: apply the design below at full strength. "
        "Use a strong directional key, high tonal contrast, sculpted deep shadows with readable detail, luminous "
        "practical accents, visible volumetric light and atmospheric effects. "
        f"Lighting: {lighting}. Effects: {effects_line}. "
        "Keep the lighting natural and physically plausible for this location: no monochrome color wash, no "
        "oversized god rays in a small room, and no overdarkening; architecture, furniture and objects must stay "
        "readable. Make atmosphere visible where space and medium justify it: layered haze, smoke, "
        "dust or localized light shafts, scaled to the room, never room-filling in a tight interior. Let the "
        "light change apparent color, brightness, shadow and speculars; keep focal objects readable; do not "
        "crush them into black. "
        "HARD LOCK: keep camera, framing, crop, aspect ratio, perspective, architecture, every person, pose, "
        "object identity, count, position, proportion and silhouette unchanged. Do not add, remove, "
        "replace, mirror or resize objects; no new props, light sources, creatures or text. Do not redraw "
        "or regenerate the plate. Enhance existing surface texture (metal grain, wear, soot, rust, moisture, pores, "
        "cracks, weave, scratches) through raking light and microcontrast; the result must be visibly crisper and "
        "richer, with tactile microdetail and wet or dusty speculars, not soft painterly surfaces. "
        "This block overrides all earlier light wording."
    )


def normalize_profile_output(payload: Any) -> dict[str, str]:
    """Validate one model answer for one location.

    The model is allowed to return extra prose keys; only the two canonical
    fields are accepted.  Missing fields, non-strings and over-budget text are
    rejected instead of silently truncated.
    """
    if not isinstance(payload, Mapping):
        raise ValueError("ответ модели должен быть JSON-объектом")
    missing = [key for key in _PROFILE_KEYS if key not in payload]
    if missing:
        raise ValueError("нет обязательных полей: " + ", ".join(missing))
    try:
        lighting = _clean(payload.get("lighting"))
        effects = _clean(payload.get("effects"))
    except ValueError as exc:
        raise ValueError(f"поля lighting/effects должны быть строками: {exc}") from exc
    if not lighting:
        raise ValueError("lighting пуст")
    if len(lighting) > MAX_LIGHTING_CHARS:
        raise ValueError(f"lighting длиннее {MAX_LIGHTING_CHARS} символов")
    if len(effects) > MAX_EFFECTS_CHARS:
        raise ValueError(f"effects длиннее {MAX_EFFECTS_CHARS} символов")
    return {"lighting": lighting, "effects": effects}


def _profile_sha(lighting: str, effects: str, prompt: str) -> str:
    return _sha256(
        {
            "version": PROFILE_VERSION,
            "lighting": lighting,
            "effects": effects,
            "prompt": prompt,
        }
    )


def make_profile(
    location_id: str,
    values: Mapping[str, Any],
    *,
    source_key: str,
    previous: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    normalized = normalize_profile_output(values)
    prompt = compile_light_block(normalized)
    sha = _profile_sha(normalized["lighting"], normalized["effects"], prompt)
    old_sha = str((previous or {}).get("profile_sha") or "")
    old_revision = int((previous or {}).get("revision") or 0)
    revision = old_revision if old_sha == sha and old_revision > 0 else old_revision + 1
    return {
        "location_id": str(location_id),
        "version": PROFILE_VERSION,
        "lighting": normalized["lighting"],
        "effects": normalized["effects"],
        "prompt": prompt,
        "profile_sha": sha,
        "source_key": str(source_key),
        "revision": revision,
        "updated_at": _now(),
    }


def empty_store() -> dict[str, Any]:
    return {"version": 1, "updated_at": None, "locations": {}}


def load_profiles(project: Any) -> dict[str, Any]:
    path = profiles_path(project)
    if not path.is_file():
        return empty_store()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        raise LocationLightError(f"файл профилей света повреждён: {path}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("locations"), dict):
        raise LocationLightError(f"файл профилей света имеет неверный формат: {path}")
    locations: dict[str, Any] = {}
    for key, value in payload["locations"].items():
        if not isinstance(value, dict):
            continue
        if not str(value.get("lighting") or "").strip():
            continue
        row = dict(value)
        row["location_id"] = str(row.get("location_id") or key)
        # Older/edited files may have the fields without a derived prompt.
        if not str(row.get("prompt") or "").strip():
            try:
                row["prompt"] = compile_light_block(row)
            except ValueError:
                continue
        row["profile_sha"] = str(row.get("profile_sha") or _profile_sha(
            str(row.get("lighting") or ""), str(row.get("effects") or ""), str(row.get("prompt") or "")
        ))
        row["revision"] = int(row.get("revision") or 1)
        locations[str(key)] = row
    out = dict(payload)
    out["version"] = int(payload.get("version") or 1)
    out["locations"] = locations
    return out


def invalidate_source_keys(project: Any) -> int:
    """Make every stored profile stale without throwing its content away.

    Used by an explicit "Перезапустить" of the light text node.  Removing only
    ``source_key`` means the next run re-asks the model for every location but
    still has the previous content available for revision/`profile_sha`
    comparison.  A failed/partial retry then recomputes only the locations
    that did not get their fresh answer yet.
    """
    path = profiles_path(project)
    if not path.is_file():
        return 0
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        raise LocationLightError(f"файл профилей света повреждён: {path}") from exc
    rows = payload.get("locations") if isinstance(payload, dict) else None
    if not isinstance(rows, dict):
        raise LocationLightError(f"файл профилей света имеет неверный формат: {path}")
    changed = 0
    for row in rows.values():
        if isinstance(row, dict) and "source_key" in row:
            row.pop("source_key", None)
            changed += 1
    if changed:
        payload["updated_at"] = _now()
        save_profiles(project, payload)
    return changed


def save_profiles(project: Any, payload: Mapping[str, Any]) -> Path:
    path = profiles_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False)
    except (TypeError, ValueError) as exc:
        raise LocationLightError("профиль света не сериализуется") from exc
    tmp = path.with_name(path.name + ".part")
    try:
        tmp.write_text(text + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise LocationLightError(f"не удалось записать профиль света: {path}") from exc
    return path


def profile_for(
    profiles: Mapping[str, Any] | None, location_id: str | None
) -> dict[str, Any] | None:
    key = str(location_id or "")
    if not key or not isinstance(profiles, Mapping):
        return None
    row = (profiles.get("locations") or {}).get(key)
    return dict(row) if isinstance(row, Mapping) else None


def source_key(*, location_id: str, passport: Any, scenes: Sequence[Mapping[str, Any]], master: str) -> str:
    """Fingerprint of everything that can change this location's answer."""
    return _sha256(
        {
            "version": PROFILE_VERSION,
            "location_id": str(location_id),
            "passport": passport,
            "scenes": list(scenes),
            "master": master,
        }
    )


def spatial_plan(project: Any) -> dict[str, Any]:
    path = Path(project.data_dir) / "spatial-layout-v1.json"
    if not path.is_file():
        raise LocationLightError("нет пространственного плана: сначала нода «Локации»")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        raise LocationLightError("файл spatial-layout-v1.json повреждён") from exc
    plan = payload.get("plan") if isinstance(payload, dict) else None
    if not isinstance(plan, dict) or not isinstance(plan.get("locations"), dict):
        raise LocationLightError("в spatial-layout-v1.json нет plan.locations")
    if not isinstance(plan.get("scenes"), dict):
        raise LocationLightError("в spatial-layout-v1.json нет plan.scenes")
    return plan


def scene_context(attrs: Mapping[str, Any] | None) -> dict[str, Any]:
    """The subset of a scene that can affect lighting, without camera data."""
    attrs = attrs if isinstance(attrs, Mapping) else {}
    out: dict[str, Any] = {}
    for source, target in (
        ("место", "место"),
        ("событие", "событие"),
        ("сцена", "сцена"),
        ("логика_сцены", "логика"),
    ):
        value = attrs.get(source)
        if isinstance(value, str) and value.strip():
            out[target] = " ".join(value.split())
        elif isinstance(value, (dict, list)) and value:
            out[target] = value
    return out


def light_effects_view(profiles: Mapping[str, Any] | None) -> dict[str, Any]:
    """Small projection for the Studio result panel."""
    rows: list[dict[str, Any]] = []
    for key, value in ((profiles or {}).get("locations") or {}).items():
        if not isinstance(value, Mapping):
            continue
        rows.append(
            {
                "location_id": str(value.get("location_id") or key),
                "lighting": str(value.get("lighting") or ""),
                "effects": str(value.get("effects") or ""),
                "prompt": str(value.get("prompt") or ""),
                "revision": int(value.get("revision") or 0),
                "profile_sha": str(value.get("profile_sha") or ""),
                "source_key": str(value.get("source_key") or ""),
                "updated_at": str(value.get("updated_at") or ""),
            }
        )
    rows.sort(key=lambda row: row["location_id"])
    return {
        "updated_at": (profiles or {}).get("updated_at"),
        "count": len(rows),
        "locations": rows,
    }


def profile_block(profile: Mapping[str, Any] | None) -> str:
    return str((profile or {}).get("prompt") or "").strip()


def has_profile(profile: Mapping[str, Any] | None) -> bool:
    return bool(profile and str(profile.get("lighting") or "").strip() and str(profile.get("prompt") or "").strip())


__all__ = [
    "LocationLightError",
    "MAX_EFFECTS_CHARS",
    "MAX_LIGHTING_CHARS",
    "PROFILES_FILENAME",
    "compile_light_block",
    "empty_store",
    "has_profile",
    "invalidate_source_keys",
    "light_effects_view",
    "load_profiles",
    "make_profile",
    "normalize_profile_output",
    "profile_block",
    "profile_for",
    "profiles_path",
    "save_profiles",
    "scene_context",
    "source_key",
    "spatial_plan",
]
