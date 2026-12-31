"""Images count accepted shot artifacts, never request progress or bare files."""
import asyncio
import json
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.models import ArtifactKind
from app.services.node_progress import _accepted_image_progress
from app.services.plan_cinema import image_prompt_refs_v2, shots_render


@pytest.fixture
def setup(tmp_path, monkeypatch):
    project = SimpleNamespace(id=1, data_dir=tmp_path)
    node = SimpleNamespace(node_key="images", started_at=datetime(2026, 1, 1))
    cards = [(1, {"id": f"S1-K{i}", "image_prompt": {"status": "ready", "source_fingerprint": "source"}})
             for i in range(1, 5)]
    ref = tmp_path / "reference.png"
    ref.write_bytes(b"reference" * 10)
    output = shots_render.shot_path(project, "S1-K1")
    output.parent.mkdir(parents=True)
    output.write_bytes(b"image" * 20)
    artifact = SimpleNamespace(kind=ArtifactKind.scene_image, path=str(output),
                               meta={"shot_id": "S1-K1", "fingerprint": "v2:current",
                                     "source_fingerprint": "source"})
    calls = []

    async def resolve(session, project, card):
        calls.append(card["id"])
        return SimpleNamespace(fingerprint="v2:current", refs=[ref])

    monkeypatch.setattr(image_prompt_refs_v2, "resolve_card_refs", resolve)
    return project, node, cards, artifact, ref, calls


@pytest.mark.asyncio
async def test_accepted_units_survive_transient_resolver_failure_and_duplicate_cards(setup, monkeypatch):
    project, node, cards, artifact, ref, calls = setup
    assert await _accepted_image_progress(None, project, node, cards + cards[:1], [artifact]) == (1, 4)

    async def unavailable(*args):
        raise RuntimeError("temporary reference resolver failure")

    monkeypatch.setattr(image_prompt_refs_v2, "resolve_card_refs", unavailable)
    assert await _accepted_image_progress(None, project, node, list(reversed(cards)), [artifact]) == (1, 4)
    assert calls == ["S1-K1"]
    # Changing real reference bytes invalidates old acceptance, rather than max-ing percent.
    ref.write_bytes(b"new reference" * 10)
    assert await _accepted_image_progress(None, project, node, cards, [artifact]) == (0, 4)


@pytest.mark.asyncio
async def test_pair_end_images_count_as_separate_progress_units(setup):
    project, node, cards, artifact, ref, calls = setup
    cards[0][1]["image_prompt"]["end"] = {"prompt": "END"}
    end_id = shots_render.end_shot_id("S1-K1")
    end_path = shots_render.shot_path(project, end_id)
    end_path.parent.mkdir(parents=True, exist_ok=True)
    end_path.write_bytes(b"end" * 20)
    end_artifact = SimpleNamespace(kind=ArtifactKind.scene_image, path=str(end_path),
                                   meta={"shot_id": end_id, "fingerprint": "v2:end",
                                         "source_fingerprint": "source"})
    assert await _accepted_image_progress(None, project, node, cards, [artifact, end_artifact]) == (2, 5)


@pytest.mark.asyncio
async def test_new_run_or_input_change_does_not_reuse_old_acceptance(setup, monkeypatch):
    project, node, cards, artifact, ref, calls = setup
    assert await _accepted_image_progress(None, project, node, cards, [artifact]) == (1, 4)

    async def unavailable(*args):
        raise RuntimeError("unavailable")

    monkeypatch.setattr(image_prompt_refs_v2, "resolve_card_refs", unavailable)
    node.started_at += timedelta(seconds=1)
    assert await _accepted_image_progress(None, project, node, cards, [artifact]) == (0, 4)
    node.started_at -= timedelta(seconds=1)
    cards[0][1]["image_prompt"]["source_fingerprint"] = "new-source"
    assert await _accepted_image_progress(None, project, node, cards, [artifact]) == (0, 4)


@pytest.mark.asyncio
async def test_bare_file_wrong_fingerprint_duplicate_artifact_and_skips(setup):
    project, node, cards, artifact, ref, calls = setup
    cards.append((1, {"id": "skip", "image_prompt": {"status": "skipped_unsupported_layout"}}))
    assert await _accepted_image_progress(None, project, node, cards, []) == (0, 4)
    artifact.meta["fingerprint"] = "v2:stale"
    assert await _accepted_image_progress(None, project, node, cards, [artifact]) == (0, 4)
    artifact.meta["fingerprint"] = "v2:current"
    assert await _accepted_image_progress(None, project, node, cards, [artifact, artifact]) == (1, 4)
    stale = SimpleNamespace(kind=artifact.kind, path=artifact.path,
                            meta={**artifact.meta, "fingerprint": "old"})
    assert await _accepted_image_progress(None, project, node, cards, [stale, artifact]) == (1, 4)
    shots_render.shot_path(project, "S1-K1").unlink()
    assert await _accepted_image_progress(None, project, node, cards, [artifact]) == (0, 4)


@pytest.mark.asyncio
async def test_denominator_is_frozen_before_resolver_refreshes_orm_card(setup, monkeypatch):
    project, node, cards, artifact, ref, calls = setup

    async def mutate(session, project, card):
        cards[1][1]["image_prompt"]["status"] = "skipped_unsupported_layout"
        return SimpleNamespace(fingerprint="v2:current", refs=[ref])

    monkeypatch.setattr(image_prompt_refs_v2, "resolve_card_refs", mutate)
    assert await _accepted_image_progress(None, project, node, cards, [artifact]) == (1, 4)
    assert await _accepted_image_progress(None, project, node, cards, [artifact]) == (1, 3)


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["output", "reference"])
@pytest.mark.parametrize("restore_mtime", [False, True])
async def test_same_size_content_change_invalidates_hash_cache(setup, monkeypatch, target, restore_mtime):
    project, node, cards, artifact, ref, calls = setup
    assert await _accepted_image_progress(None, project, node, cards, [artifact]) == (1, 4)

    async def unavailable(*args):
        raise RuntimeError("unavailable")

    monkeypatch.setattr(image_prompt_refs_v2, "resolve_card_refs", unavailable)
    path = Path(artifact.path) if target == "output" else ref
    before = path.stat()
    path.write_bytes(b"x" * before.st_size)
    # Explicit nanoseconds also avoid depending on filesystem clock resolution.
    mtime = before.st_mtime_ns if restore_mtime else before.st_mtime_ns + 1_000_000
    os.utime(path, ns=(before.st_atime_ns, mtime))
    assert path.stat().st_size == before.st_size
    assert await _accepted_image_progress(None, project, node, cards, [artifact]) == (0, 4)


@pytest.mark.asyncio
async def test_hashing_keeps_event_loop_responsive_and_reuses_stable_files(setup, monkeypatch):
    from app.services import node_progress

    project, node, cards, artifact, ref, calls = setup
    entered = threading.Event()
    release = threading.Event()
    real_digest = node_progress.hashlib.file_digest
    digest_calls = []

    def slow_digest(stream, algorithm):
        digest_calls.append(stream.name)
        entered.set()
        assert release.wait(2), "event loop did not release hashing worker"
        return real_digest(stream, algorithm)

    monkeypatch.setattr(node_progress.hashlib, "file_digest", slow_digest)
    task = asyncio.create_task(_accepted_image_progress(None, project, node, cards, [artifact]))
    try:
        for _ in range(100):
            if entered.is_set():
                break
            await asyncio.sleep(0.01)
        assert entered.is_set()
        assert not task.done()
    finally:
        release.set()
    assert await task == (1, 4)
    assert len(digest_calls) == 2
    assert await _accepted_image_progress(None, project, node, cards, [artifact]) == (1, 4)
    assert len(digest_calls) == 2


def test_progress_save_survives_transient_windows_permission_error(tmp_path, monkeypatch):
    from app.services import node_progress

    path = tmp_path / "accepted.images.json"
    real_replace = node_progress.os.replace
    calls: list[str] = []

    def flaky_replace(source, target):
        calls.append(str(target))
        if len(calls) < 3:
            raise PermissionError(5, "access denied")
        return real_replace(source, target)

    monkeypatch.setattr(node_progress.os, "replace", flaky_replace)
    monkeypatch.setattr(node_progress.time, "sleep", lambda _seconds: None)
    node_progress._save_image_progress(path, {"accepted": {"S1-K1": {}}, "total": 4})
    assert json.loads(path.read_text(encoding="utf-8"))["total"] == 4
    assert len(calls) == 3
    assert not list(tmp_path.glob("*.tmp"))
