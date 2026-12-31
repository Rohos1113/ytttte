"""Выбор прошлой картинки как текущей во всех пяти нодах генерации.

Проверяем не только замену байтов: текущая версия должна уйти в архив,
промт/описание остаться от текущей версии, а паспорт выбранной загрузки —
перенестись на выбранную.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from PIL import Image

from app.db import session_scope
from app.models import Artifact, ArtifactKind, Project, ProjectStatus
from app.services.image_history import (
    archive_file,
    scan_archived,
    sha256_file,
    upload_metadata,
)
from app.services.image_history_restore import restore_version


CASES = [
    (
        "locations",
        "location_reference",
        "loc:f16",
        "f16",
        "published/f16.png",
        {"location_code": "f16"},
    ),
    (
        "heroes",
        "hero_reference",
        "hero:c01",
        "c01",
        "characters/c01.png",
        {"hero_code": "c01"},
    ),
    (
        "items",
        "item_reference",
        "item:predmet1",
        "predmet1",
        "items/predmet1.png",
        {"item_id": "predmet1", "item_index": 1},
    ),
    (
        "backgrounds",
        "background_reference",
        "bg:f22",
        "f22",
        "backgrounds/f22.png",
        {"background": "f22"},
    ),
    (
        "frames",
        "scene_image",
        "frame:1-s1",
        "1-s1",
        "frames/1-s1.png",
        {"frame_number": 1, "shot_id": "s1"},
    ),
]


def _png(path: Path, color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), color).save(path, format="PNG")
    return path


@pytest.mark.parametrize("scope,kind_name,unit_key,code,relative_path,identity", CASES)
async def test_restore_selected_version_for_every_image_node(
    scope: str,
    kind_name: str,
    unit_key: str,
    code: str,
    relative_path: str,
    identity: dict,
) -> None:
    async with session_scope() as session:
        project = Project(
            slug=f"restore-{scope}-{uuid.uuid4().hex[:8]}",
            topic="t",
            status=ProjectStatus.new,
            meta={},
            item_descriptions=["Текущее описание предмета"],
        )
        session.add(project)
        await session.flush()

        target = project.data_dir / relative_path
        _png(target, (220, 40, 40))
        selected_digest = sha256_file(target)

        # Выбранная версия уже лежит в центральном архиве как загрузка.
        upload_passport = upload_metadata(
            "selected-old.png",
            content_type="image/png",
            stored_sha=selected_digest,
            request_id=f"req-{scope}",
        )
        selected_meta = {
            **identity,
            "prompt": f"OLD {scope} PROMPT",
            "description": "OLD DESCRIPTION",
            **upload_passport,
        }
        archived = archive_file(
            project,
            scope,
            unit_key,
            target,
            source="upload",
            artifact_meta=selected_meta,
            archived_reason="before_overwrite",
        )
        assert archived and archived["sha256"] == selected_digest

        # Сейчас опубликована новая версия с текущим текстом и вердиктом.
        _png(target, (40, 80, 220))
        current_digest = sha256_file(target)
        current_meta = {
            **identity,
            "prompt": f"CURRENT {scope} PROMPT",
            "description": "CURRENT DESCRIPTION",
            "verdict": "fail",
            "score": 12,
            "checked_at": "2026-01-01T00:00:00Z",
            "node_check_variant_id": "variant-current",
        }
        manifest = project.data_dir / "published" / f"{code}.json"
        if scope == "locations":
            manifest.write_text(json.dumps({"before": True}), encoding="utf-8")
            project.meta = {
                "published_location_references": {
                    code: {
                        "path": str(target),
                        "sha256": current_digest,
                        "manifest": str(manifest),
                    }
                }
            }
        artifact = Artifact(
            project_id=project.id,
            kind=getattr(ArtifactKind, kind_name),
            uuid=uuid.uuid4().hex,
            path=str(target),
            meta=current_meta,
        )
        session.add(artifact)
        await session.commit()

        result = await restore_version(
            session,
            project,
            scope,
            unit_key,
            image_sha256=selected_digest,
        )
        await session.commit()

        assert result["image_sha256"] == selected_digest
        assert result["unchanged"] is False
        assert sha256_file(target) == selected_digest

        # Прежняя текущая версия не потеряна, а лежит в архиве.
        archived_now = scan_archived(project, scope, unit_key)
        archived_by_sha = {entry["sha256"]: entry for entry in archived_now}
        assert selected_digest in archived_by_sha
        assert current_digest in archived_by_sha
        assert archived_by_sha[current_digest]["meta"]["archived_reason"] == "before_restore"

        stored = await session.get(Artifact, result["artifact_id"])
        assert stored is not None
        meta = dict(stored.meta or {})
        assert meta["prompt"] == f"CURRENT {scope} PROMPT"
        assert meta["description"] == "CURRENT DESCRIPTION"
        assert meta["source"] == "upload"
        assert meta["upload_id"] == f"req-{scope}"
        assert meta["upload_original_filename"] == "selected-old.png"
        assert result["upload"]["upload_id"] == f"req-{scope}"
        assert "verdict" not in meta
        assert "score" not in meta
        assert "checked_at" not in meta
        assert "node_check_variant_id" not in meta

        if scope == "items":
            assert project.item_descriptions == ["Текущее описание предмета"]
        if scope == "locations":
            record = json.loads(manifest.read_text(encoding="utf-8"))
            assert record["image_path"] == str(target)
            assert record["image_sha256"] == selected_digest
            publication = project.meta["published_location_references"][code]
            assert publication["sha256"] == selected_digest


async def test_history_api_shows_upload_identity_and_selectable_version() -> None:
    """В истории видно, что версия загружена вручную, и её можно выбрать."""
    from app.web.routers.project_ops import node_check_history

    async with session_scope() as session:
        project = Project(
            slug=f"history-api-{uuid.uuid4().hex[:8]}",
            topic="t",
            status=ProjectStatus.new,
            meta={},
        )
        session.add(project)
        await session.flush()
        target = _png(
            project.data_dir / "characters" / "c07.png",
            (120, 60, 200),
        )
        digest = sha256_file(target)
        passport = upload_metadata(
            "portrait-from-user.png",
            content_type="image/png",
            stored_sha=digest,
            request_id="upload-api-test",
        )
        session.add(
            Artifact(
                project_id=project.id,
                kind=ArtifactKind.hero_reference,
                uuid=uuid.uuid4().hex,
                path=str(target),
                meta={
                    "hero_code": "c07",
                    "prompt": "Текущий промт персонажа",
                    **passport,
                },
            )
        )
        await session.commit()

        history = await node_check_history(
            project.id,
            "heroes",
            "hero:c07",
            300,
            0,
            session,
        )
        assert history["total"] == 1
        row = history["items"][0]
        assert row["source"] == "upload"
        assert row["upload"]["upload_id"] == "upload-api-test"
        assert row["upload"]["upload_original_filename"] == "portrait-from-user.png"
        assert row["image_sha256"] == digest
        assert row["selectable"] is True
        assert row["prompt"] == "Текущий промт персонажа"
