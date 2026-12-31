"""Scores drive decisions and selected immutable bytes drive real consumers."""
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.contracts.node_sheet_check import MechanicScore, NodeCheckCell, NodeCheckReport
from app.db import session_scope
from app.models import Artifact, Project, ProjectStatus
from app.services import node_check_variants as variants
from app.services import node_sheet_check as checks
from app.web.routers.project_ops import _node_check_settings_patch


def test_scores_override_model_verdict_and_keep_legacy_fraction():
    mechanics = [{"id": "a", "enabled": True, "threshold": 80}, {"id": "b", "enabled": False, "threshold": 100}]
    cell = NodeCheckCell(unit="loc:f1", verdict="pass", score=1,
                         mechanic_scores=[{"id": "a", "score": 79, "reason": "visible defect"}], regen_prompt="fix")
    entry = checks._verdict_from_cell(cell, cycle=1, now="now", mechanics=mechanics)
    assert entry["verdict"] == "fail"
    assert entry["score"] == .79 and entry["score_percent"] == 79
    cell.mechanic_scores[0].score = 80
    assert checks._verdict_from_cell(cell, cycle=1, now="now", mechanics=mechanics)["verdict"] == "pass"


def test_missing_enabled_score_is_analysis_error():
    with pytest.raises(RuntimeError, match="ошибка анализа"):
        checks._verdict_from_cell(NodeCheckCell(unit="loc:f1", verdict="fail", regen_prompt="fix"), cycle=1,
                                  now="now", mechanics=[{"id": "a", "enabled": True, "threshold": 80}])


@pytest.mark.parametrize("score", [-1, 101, float("nan"), True, "80"])
def test_score_contract_rejects_invalid_values(score):
    with pytest.raises(ValidationError):
        MechanicScore(id="a", score=score, reason="reason")


@pytest.mark.parametrize("value", [-1, 101, True, "80", None, float("nan")])
def test_threshold_api_rejects_invalid_values(value):
    with pytest.raises(HTTPException):
        _node_check_settings_patch({"thresholds": {"check_1": value}}, "locations")


def test_settings_defaults_and_custom_threshold():
    config = checks.normalize_settings({"custom_mechanics": [{"id": "custom_light", "title": "Light", "rule": "one sun", "threshold": 65}]})
    assert config["best_variant_mode"] == "confirm"
    assert all(m["threshold"] == 80 for m in checks.mechanics_for("items"))
    assert checks.mechanics_for("items", config)[-1]["threshold"] == 65
    assert _node_check_settings_patch({"best_variant_mode": "auto", "thresholds": {"check_1": 0}}, "items")["thresholds"] == {"check_1": 0}
    with pytest.raises(HTTPException):
        _node_check_settings_patch({"best_variant_mode": "maybe"}, "items")


def test_partial_settings_maps_merge_existing_values():
    before = checks.normalize_settings({"thresholds": {"check_1": 90, "check_2": 75},
                                       "mechanics": {"check_1": False}, "rule_texts": {"check_1": "old"}})
    after = checks.normalize_settings({"thresholds": {"check_2": 85}, "mechanics": {"check_2": False},
                                       "rule_texts": {"check_2": "new"}}, base=before)
    assert after["thresholds"] == {"check_1": 90, "check_2": 85}
    assert after["mechanics"] == {"check_1": False, "check_2": False}
    assert after["rule_texts"] == {"check_1": "old", "check_2": "new"}


def test_ranking_pass_then_failed_count_average_weakest():
    thresholds = {"a": 80, "b": 80}
    def version(a, b):
        return {"verdict": "pass" if min(a, b) >= 80 else "fail", "mechanic_scores": [{"id": "a", "score": a}, {"id": "b", "score": b}]}
    assert variants.rank(version(80, 80), thresholds) > variants.rank(version(79, 100), thresholds)
    assert variants.rank(version(79, 81), thresholds) > variants.rank(version(79, 79), thresholds)
    assert variants.rank(version(79, 99), thresholds) > variants.rank(version(79, 81), thresholds)
    assert variants.rank(version(78, 92), thresholds) > variants.rank(version(70, 100), thresholds)


def test_snapshot_and_evaluations_remain_immutable(tmp_path):
    original = tmp_path / "current.png"
    original.write_bytes(b"original")
    frozen = variants.snapshot(original, unit_key="loc:f1")
    entry = {"variant_id": frozen["id"], "image_path": frozen["path"], "original_path": frozen["original_path"],
             "image_sha256": frozen["id"], "checked_at": "now", "verdict": "fail", "mechanic_scores": [{"id": "a", "score": 50, "reason": "bad"}]}
    state = variants.add_evaluation({}, entry, {"a": 80})
    entry["mechanic_scores"][0]["score"] = 100
    original.write_bytes(b"new version")
    assert Path(frozen["path"]).read_bytes() == b"original"
    assert state["variants"][0]["evaluations"][0]["mechanic_scores"][0]["score"] == 50


@pytest.mark.parametrize("scope,key,meta", [
    ("locations", "loc:f1", {"location_code": "f1"}),
    ("heroes", "hero:c01", {"excel_id": "c01"}),
    ("items", "item:predmet1", {"item_index": 1}),
    ("backgrounds", "bg:f1", {"background": "f1"}),
    ("frames", "frame:1", {}),
])
async def test_manual_accept_replaces_real_file_artifact_and_preserves_fail(tmp_path, scope, key, meta):
    original = tmp_path / f"{scope}.png"
    original.write_bytes(b"best old bytes")
    frozen = variants.snapshot(original, unit_key=key)
    variant = {**frozen, "verdict": "fail", "score": .7, "score_percent": 70, "mechanic_scores": []}
    original.write_bytes(b"worse new bytes")
    async with session_scope() as session:
        project = Project(slug=uuid.uuid4().hex, topic="t", status=ProjectStatus.new, meta={})
        session.add(project)
        await session.flush()
        artifact = Artifact(project_id=project.id, kind=variants.KINDS[scope], uuid=uuid.uuid4().hex, path=str(original), meta=meta)
        session.add(artifact)
        await session.flush()
        variant["artifact_id"] = artifact.id
        checks._write_scope(project, scope, units={key: {"variants": [variant], "best_variant_id": variant["id"]}})
        recommendation = await variants.select_variant(session, project, scope, key, variant["id"], False)
        assert recommendation["needs_variant_approval"] is True
        assert original.read_bytes() == b"worse new bytes"
        result = await variants.select_variant(session, project, scope, key, variant["id"], True)
        assert original.read_bytes() == b"best old bytes"
        assert artifact.path == str(original)
        assert result["verdict"] == "fail" and not result["needs_variant_approval"]


@pytest.mark.parametrize("best_mode", ["auto", "confirm"])
async def test_cycle_limit_selects_best_failed_version_or_requests_confirmation(tmp_path, monkeypatch, best_mode):
    from PIL import Image

    path = tmp_path / "current.png"
    Image.new("RGB", (16, 16), "red").save(path)
    original = path.read_bytes()
    async with session_scope() as session:
        project = Project(slug=uuid.uuid4().hex, topic="t", status=ProjectStatus.new,
                          meta={"node_checks": {"items": {"settings": {
                              "mode": "auto", "max_cycles": 2, "best_variant_mode": best_mode}}}})
        session.add(project)
        await session.commit()
        pid = project.id
    unit = checks.Unit(key="item:predmet1", title="item", images=[path])
    monkeypatch.setattr(checks, "list_units", AsyncMock(return_value=[unit]))
    calls = 0

    async def ask(*args):
        nonlocal calls
        calls += 1
        score = 70 if calls == 1 else 20
        return NodeCheckReport(cells=[NodeCheckCell(unit=unit.key, verdict="pass", regen_prompt="fix",
            mechanic_scores=[{"id": m["id"], "score": score, "reason": "visible"}
                             for m in checks.mechanics_for("items")])]), "qwen"

    async def regenerate(*args):
        Image.new("RGB", (16, 16), "blue").save(path)
        return path

    monkeypatch.setattr(checks, "_ask", ask)
    monkeypatch.setattr(checks, "_regen_unit", regenerate)
    await checks._run(pid, "items", None, "default")
    async with session_scope() as session:
        project = await session.get(Project, pid)
        state = checks.read_scope_state(project, "items")
        result = state["units"][unit.key]
        assert state["job"]["status"] == "done"
        assert len(result["variants"]) == 2
        assert result["verdict"] == "fail"
        best = next(v for v in result["variants"] if v["id"] == result["best_variant_id"])
        assert best["score_percent"] == 70
        if best_mode == "auto":
            assert path.read_bytes() == original
            assert result["selected_variant_id"] == result["best_variant_id"]
            assert not result["needs_variant_approval"]
        else:
            assert path.read_bytes() != original
            assert result["selected_variant_id"] != result["best_variant_id"]
            assert result["needs_variant_approval"]
            assert result["recommended_variant_id"] == result["best_variant_id"]


@pytest.mark.parametrize("shot", ["S1-K2", "s2"])
async def test_frame_accept_restores_artifact_and_canonical_shot(tmp_path, shot):
    from app.services.plan_cinema.shots_render import shot_path

    image = tmp_path / f"{shot}.png"
    image.write_bytes(b"old shot")
    version = variants.snapshot(image, unit_key=f"frame:1-{shot}")
    image.write_bytes(b"new shot")
    async with session_scope() as session:
        project = Project(slug=uuid.uuid4().hex, topic="t", status=ProjectStatus.new, meta={})
        session.add(project)
        await session.flush()
        artifact = Artifact(project_id=project.id, kind="scene_image", uuid=uuid.uuid4().hex,
                            path=str(image), meta={"shot_id": shot, "frame_number": 1})
        session.add(artifact)
        await session.flush()
        version["artifact_id"] = artifact.id
        state = {}
        await variants.activate(session, project, "frames", f"frame:1-{shot}", state, version)
        assert Path(artifact.path).read_bytes() == b"old shot"
        if shot.startswith("S"):
            assert Path(artifact.path) == shot_path(project, shot)
        else:
            assert Path(artifact.path) == image


async def test_location_manual_accept_restores_publication_manifest(tmp_path):
    import json

    image = tmp_path / "location.png"
    image.write_bytes(b"old")
    manifest = tmp_path / "location.json"
    manifest.write_text(json.dumps({"image_path": str(image), "image_sha256": variants.sha256(image),
                                    "location_code": "f1", "prompt": "old prompt"}), encoding="utf-8")
    async with session_scope() as session:
        project = Project(slug=uuid.uuid4().hex, topic="t", status=ProjectStatus.new,
            meta={"published_location_references": {"f1": {"path": str(image), "manifest": str(manifest)}}})
        session.add(project)
        await session.flush()
        version = variants.snapshot(image, unit_key="loc:f1")
        await variants.capture_context(session, project, "locations", "loc:f1", version)
        image.write_bytes(b"new")
        project.meta = {"published_location_references": {"f1": {"path": "new.png"}}}
        state = {"variants": [version]}
        await variants.activate(session, project, "locations", "loc:f1", state, version)
        publication = project.meta["published_location_references"]["f1"]
        assert Path(publication["path"]).read_bytes() == b"old"
        saved = json.loads(Path(publication["manifest"]).read_text(encoding="utf-8"))
        assert saved["image_sha256"] == variants.sha256(Path(publication["path"]))
        assert saved["prompt"] == "old prompt"


async def test_run_missing_scores_never_regenerates(tmp_path, monkeypatch):
    path = tmp_path / "input.png"
    from PIL import Image
    Image.new("RGB", (16, 16)).save(path)
    async with session_scope() as session:
        project = Project(slug=uuid.uuid4().hex, topic="t", status=ProjectStatus.new,
                          meta={"node_checks": {"items": {"settings": {"mode": "auto"}}}})
        session.add(project)
        await session.commit()
        pid = project.id
    monkeypatch.setattr(checks, "list_units", AsyncMock(return_value=[checks.Unit(key="item:predmet1", title="item", images=[path])]))
    monkeypatch.setattr(checks, "_ask", AsyncMock(return_value=(NodeCheckReport(cells=[NodeCheckCell(unit="item:predmet1", verdict="fail", regen_prompt="fix")]), "qwen")))
    regen = AsyncMock()
    monkeypatch.setattr(checks, "_regen_unit", regen)
    await checks._run(pid, "items", None, "default")
    regen.assert_not_awaited()
    async with session_scope() as session:
        project = await session.get(Project, pid)
        job = checks.read_scope_state(project, "items")["job"]
        assert job["status"] == "error" and "ошибка анализа" in job["error"]
