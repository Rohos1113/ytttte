"""Deterministic auto-check concurrency and strict vision routing, without network."""
from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.contracts.node_sheet_check import NodeCheckCell, NodeCheckReport
from app.db import session_scope
from app.models import Project, ProjectStatus
from app.services import node_sheet_check as nsc


async def _project():
    async with session_scope() as session:
        project = Project(slug=f"auto-queue-{uuid.uuid4().hex}", topic="t",
                          status=ProjectStatus.new, meta={})
        session.add(project)
        await session.flush()
        nsc.write_settings(project, "locations", {"auto_check": True})
        return project.id


def _unit(tmp_path, name):
    path = tmp_path / f"{name}.png"
    path.write_bytes(b"image")
    return nsc.Unit(key=f"loc:{name}", title=name, images=[path])


async def _finish(project_id):
    while task := nsc._tasks.get((project_id, "locations")):
        await asyncio.wait_for(task, 3)


async def test_images_arriving_during_check_are_coalesced_and_drained(tmp_path, monkeypatch):
    project_id = await _project()
    a, b, c = [_unit(tmp_path, name) for name in "abc"]
    units = [a]
    entered, release = asyncio.Event(), asyncio.Event()
    checked = []

    async def collect(session, project, scope, unit_keys=None):
        return [u for u in units if not unit_keys or u.key in unit_keys]

    async def check(pid, prompt, group, start, cache, *, cycle=1, mechanics=None):
        checked.append([u.key for u in group])
        if len(checked) == 1:
            entered.set()
            await release.wait()
        now = nsc._utc_now()
        return ({u.key: {"verdict": "pass", "checked_at": now, "cycle": 1} for u in group},
                start, "", "fake")

    monkeypatch.setattr(nsc, "list_units", collect)
    monkeypatch.setattr(nsc, "read_agent_prompt", lambda *a: "{{UNITS}}")
    monkeypatch.setattr(nsc, "_check_group", check)
    assert (await nsc.enqueue_auto_check(project_id, "locations", [a.key]))["started"]
    await asyncio.wait_for(entered.wait(), 3)
    units.extend([b, c])
    for unit in [b, c, b]:
        result = await nsc._auto_check_when_ready(project_id, "locations", unit.key)
        assert result["queued"]
    release.set()
    await _finish(project_id)
    assert checked == [[a.key], [b.key, c.key]]
    assert (project_id, "locations") not in nsc._pending_auto


async def test_error_does_not_reschedule_unchecked_images_forever(tmp_path, monkeypatch):
    project_id = await _project()
    unit = _unit(tmp_path, "a")
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def broken(pid, scope, keys, agent):
        calls.append(keys)
        if len(calls) == 1:
            entered.set()
            await release.wait()
        # _run records provider failures and returns without a verdict.

    monkeypatch.setattr(nsc, "_run", broken)
    monkeypatch.setattr(nsc, "list_units", AsyncMock(return_value=[unit]))
    nsc.spawn_check(project_id, "locations", [unit.key])
    await asyncio.wait_for(entered.wait(), 3)
    assert (await nsc.enqueue_auto_check(project_id, "locations", [unit.key]))["queued"]
    release.set()
    await _finish(project_id)
    assert calls == [[unit.key], [unit.key]]
    assert not nsc.is_running(project_id, "locations")
    assert (project_id, "locations") not in nsc._pending_auto


async def test_auto_check_skips_missing_primary_even_with_reference(tmp_path, monkeypatch):
    project_id = await _project()
    ref = _unit(tmp_path, "ref").images[0]
    units = [nsc.Unit(key="loc:a", title="a", missing=True, images=[ref]),
             nsc.Unit(key="loc:b", title="b"),
             nsc.Unit(key="loc:c", title="c", images=[tmp_path / "absent.png"])]
    monkeypatch.setattr(nsc, "list_units", AsyncMock(return_value=units))
    spawn = AsyncMock()
    monkeypatch.setattr(nsc, "spawn_check", spawn)
    assert not (await nsc.enqueue_auto_check(project_id, "locations"))["started"]
    spawn.assert_not_called()


async def test_concurrent_collects_do_not_discard_second_notification(tmp_path, monkeypatch):
    project_id = await _project()
    a, b = [_unit(tmp_path, name) for name in "ab"]
    collecting, finish_collect = asyncio.Event(), asyncio.Event()
    running, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def collect(session, project, scope, unit_keys=None):
        if asyncio.current_task().get_name() == "delayed-enqueue":
            collecting.set()
            await finish_collect.wait()
        return [a, b]

    async def run(pid, scope, keys, agent):
        calls.append(keys)
        if len(calls) == 1:
            running.set()
            await release.wait()

    monkeypatch.setattr(nsc, "list_units", collect)
    monkeypatch.setattr(nsc, "_run", run)
    delayed = asyncio.create_task(nsc.enqueue_auto_check(project_id, "locations", [b.key]),
                                  name="delayed-enqueue")
    await asyncio.wait_for(collecting.wait(), 3)
    assert (await nsc.enqueue_auto_check(project_id, "locations", [a.key]))["started"]
    await asyncio.wait_for(running.wait(), 3)
    finish_collect.set()
    assert (await delayed)["queued"]
    release.set()
    await _finish(project_id)
    assert calls == [[a.key], [b.key]]


async def test_provider_error_never_calls_general_route(monkeypatch):
    from app.services import gpt_client
    from app.services import montage_check_images as mci

    monkeypatch.setattr(mci, "check_model_spec", lambda: ("52pay", "qwen"))
    contexts = []

    def override():
        contexts.append("qwen")
        return nullcontext()

    monkeypatch.setattr(mci, "check_llm_override", override)
    ask = AsyncMock(side_effect=RuntimeError("provider 404"))
    client = type("Client", (), {"ask_with_files": ask})()
    monkeypatch.setattr(gpt_client, "get_gpt_client", lambda: client)
    with pytest.raises(RuntimeError, match="provider 404"):
        await nsc._ask(1, "prompt", [Path("image.png")])
    assert ask.await_count == 1
    assert contexts == ["qwen"]


async def test_missing_check_credentials_never_constructs_client(monkeypatch):
    from app.services import gpt_client
    from app.services import montage_check_images as mci

    monkeypatch.setattr(mci, "check_model_spec", lambda: None)
    client = AsyncMock()
    monkeypatch.setattr(gpt_client, "get_gpt_client", client)
    with pytest.raises(RuntimeError, match="не настроена"):
        await nsc._ask(1, "prompt", [])
    client.assert_not_called()


async def test_contract_repair_uses_same_selected_route(monkeypatch):
    from app.services import gpt_client
    from app.services import montage_check_images as mci

    monkeypatch.setattr(mci, "check_model_spec", lambda: ("52pay", "qwen"))
    contexts = []

    def override():
        contexts.append("qwen")
        return nullcontext()

    monkeypatch.setattr(mci, "check_llm_override", override)
    report = NodeCheckReport(cells=[NodeCheckCell(unit="loc:a", verdict="pass")])
    ask = AsyncMock(side_effect=["invalid JSON", json.dumps(report.model_dump())])
    monkeypatch.setattr(gpt_client, "get_gpt_client",
                        lambda: type("Client", (), {"ask_with_files": ask})())
    result, _label = await nsc._ask(1, "prompt", [])
    assert result.cells[0].unit == "loc:a"
    assert contexts == ["qwen", "qwen"]
    assert ask.await_count == 2
