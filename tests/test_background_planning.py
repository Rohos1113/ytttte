"""Independent acceptance tests: no network, no live database or image generation."""
import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.models import Entity
from app.services.plan_cinema import background_planning as bg
from app.services.plan_cinema import nodes
from app.services.plan_cinema.shot_camera import camera_plan_from_attrs
from tests.test_shot_filming import endpoint


def camera(sid, target=None):
    endpoint = {"положение": "south", "высота": "1.5m", "цель": "hero", "видимые_персонажи": [], "видимое_пространство": "door"}
    return {"shot_id": sid, "крупность": "общий", "ракурс": {"горизонтальный": "спереди", "вертикальный": "на уровне объекта", "показ": "прямой обзор"},
            "камера_начало": copy.deepcopy(endpoint), "камера_конец": copy.deepcopy(endpoint),
            "движение": {"тип": "удержание позиции", "начало": "", "траектория": "", "окончание": "", "задача": "Observe", "темп": "не применяется"},
            "переход_к_следующему": {"shot_id": target, "тип": "продолжение композиции" if target else "конец сцены", "приём": "нет", "обоснование": "Observe", "начало": "", "конец": ""}}


def frame(number=1, count=1, location="home"):
    ids = [f"S{number}-K{i + 1}" for i in range(count)]
    shots = [{"id": sid, "действие": "Action", "кто_где": "hero by door", "позы": "Standing", "реплики": [{"текст": "Exact"}], "пространство": {"state": {"private": True}}} for sid in ids]
    for i, card in enumerate(shots):
        card["съемка"] = {"задача": "Observe", "начало": endpoint(), "конец": endpoint(),
            "движение": "удержание позиции", "стык": {"следующий": ids[i + 1] if i + 1 < len(ids) else None,
            "тип": "продолжение композиции" if i + 1 < len(ids) else "конец сцены", "причина": "Observe"}}
    attrs = {"персонажи": [], "кадры": shots, "паспорт_локации": {"id": location, "revision": 1, "description": "door south"}}
    attrs["постановка_камеры"] = camera_plan_from_attrs(attrs)
    return SimpleNamespace(uuid=f"uuid{number}", number=number, attrs=attrs)


def answer(shots):
    return {"локация": {k: "Description" for k in ("описание", "свет", "время", "промт")},
            "виды": [{"id": "v01", "название": "South", "состояние": "original", "камера": {k: "south" for k in ("положение", "высота", "направление", "крупность")}, "описание": "Empty set", "промт": "Empty room", "основание": "Camera needs it"}],
            "покрытие": [{"shot_id": s["shot_id"], "начало": "v01", "конец": "v01", "путь": [], "переход": [], "обоснование": "Same point"} for s in shots]}


def test_build_all_53_and_all_endpoints_immutable():
    source = frame(count=53)
    before = copy.deepcopy(source.attrs)
    job = bg.build_jobs([source], "{{ЛОКАЦИЯ}} {{СЦЕНЫ}} {{ШОТЫ}}", ("test", "xhigh"))[0]
    assert len(job["shots"]) == 53
    for original, built in zip(source.attrs["постановка_камеры"]["шоты"], job["shots"], strict=True):
        assert built["камера"] == original
        assert built["камера"] is not original
    assert "private" not in job["prompt"]
    job["shots"][0]["камера"]["камера_конец"]["положение"] = "mutated"
    assert source.attrs == before


def test_props_nested_list_is_detached_from_source():
    source = frame()
    source.attrs["кадры"][0]["предметы"] = ["p01", {"id": "p02", "position": ["table"]}]
    before = copy.deepcopy(source.attrs)
    job = bg.build_jobs([source], "{{ШОТЫ}}", ("m", "high"))[0]
    assert job["shots"][0]["предметы"] == source.attrs["кадры"][0]["предметы"]
    job["shots"][0]["предметы"].append("p03")
    job["shots"][0]["предметы"][1]["position"].append("changed")
    assert source.attrs == before


@pytest.mark.parametrize("change", ["prompt", "camera", "model", "passport"])
def test_source_hash_changes_for_relevant_inputs(change):
    f = frame()
    original = bg.build_jobs([f], "{{ШОТЫ}}", ("m", "high"))[0]["source_key"]
    master, model = "{{ШОТЫ}}", ("m", "high")
    if change == "prompt":
        master += " extra"
    elif change == "model":
        model = ("m", "xhigh")
    elif change == "passport":
        f.attrs["паспорт_локации"]["revision"] = 2
    else:
        f.attrs["кадры"][0]["съемка"]["конец"]["точка"] = "north"
    assert bg.build_jobs([f], master, model)[0]["source_key"] != original


@pytest.mark.parametrize("change", ["missing_passport", "conflict", "old_camera"])
def test_build_rejects_invalid_sources(change):
    first, second = frame(), frame(2)
    if change == "missing_passport":
        first.attrs.pop("паспорт_локации")
    elif change == "conflict":
        second.attrs["паспорт_локации"]["revision"] = 2
    else:
        first.attrs["кадры"][0].pop("съемка")
    error = ValueError if change == "old_camera" else RuntimeError
    with pytest.raises(error):
        bg.build_jobs([first, second], "{{ШОТЫ}}", ("m", "high"))


@pytest.mark.parametrize("change", ["root_extra", "location_extra", "view_extra", "camera_extra", "binding_extra", "missing_id", "duplicate_id", "unknown_view", "unused_view", "cut_transition"])
def test_schema_closed_fields_and_exact_coverage(change):
    shots = bg.build_jobs([frame(count=2)], "{{ШОТЫ}}", ("m", "high"))[0]["shots"]
    payload = answer(shots)
    assert bg.schema_problems(payload, shots) == []
    if change == "root_extra":
        payload["extra"] = True
    elif change == "location_extra":
        payload["локация"]["extra"] = "bad"
    elif change == "view_extra":
        payload["виды"][0]["extra"] = "bad"
    elif change == "camera_extra":
        payload["виды"][0]["камера"]["extra"] = "bad"
    elif change == "binding_extra":
        payload["покрытие"][0]["extra"] = "bad"
    elif change == "missing_id":
        payload["покрытие"].pop()
    elif change == "duplicate_id":
        payload["покрытие"][1]["shot_id"] = shots[0]["shot_id"]
    elif change == "unknown_view":
        payload["покрытие"][0]["начало"] = "v99"
    elif change == "unused_view":
        payload["виды"].append({**copy.deepcopy(payload["виды"][0]), "id": "v02"})
    else:
        payload["покрытие"][0]["переход"] = ["v01"]
    assert bg.schema_problems(payload, shots)


def test_continuous_transition_accepts_explicit_view_coverage():
    shots = bg.build_jobs([frame(count=2)], "{{ШОТЫ}}", ("m", "high"))[0]["shots"]
    shots[0]["камера"]["переход_к_следующему"]["тип"] = "непрерывный переход"
    payload = answer(shots)
    payload["покрытие"][0]["переход"] = ["v01"]
    assert bg.schema_problems(payload, shots) == []


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    frames = [frame(), frame(2, location="store")]
    old = Entity(project_id=4, type="background", code="f15", name="Old", attrs={"промт": "OLD"})
    entities = [old]
    state = SimpleNamespace(writes=[], reads=0)

    async def execute(statement):
        state.reads += 1
        return SimpleNamespace(scalars=lambda: iter(entities), scalar_one=lambda: entities[-1])

    session = SimpleNamespace(execute=AsyncMock(side_effect=execute), commit=AsyncMock(), rollback=AsyncMock(), delete=AsyncMock())

    async def write_entities(_session, project, *, backgrounds):
        state.writes.append(copy.deepcopy(backgrounds))
        card = backgrounds[0]
        entities.append(Entity(project_id=project.id, type="background", code=card["id"], name=card["место"], attrs={"промт": card["промт"]}))

    apply = SimpleNamespace(load_scenes=AsyncMock(return_value=frames), write_entities=AsyncMock(side_effect=write_entities),
        write_scene_attrs=AsyncMock(), save_artifact=Mock(return_value=tmp_path / "backgrounds-v2.json"))
    monkeypatch.setattr(nodes, "_apply", lambda: apply)
    monkeypatch.setattr(nodes, "node_llm_choice", lambda *a: ("test", "xhigh"))
    jobs = bg.build_jobs(frames, "{{ЛОКАЦИЯ}} {{ШОТЫ}}", ("test", "xhigh"))

    async def ask(_project, _node, prompt, _note):
        job = next(j for j in jobs if j["prompt"] == prompt)
        return json.dumps(answer(job["shots"]), ensure_ascii=False)

    ask_mock = AsyncMock(side_effect=ask)
    monkeypatch.setattr(nodes, "_ask_text", ask_mock)
    monkeypatch.setattr(nodes, "_ask_json", AsyncMock(side_effect=AssertionError("No auto-repair")))
    from app.services.plan_cinema import backgrounds_render
    monkeypatch.setattr(backgrounds_render, "prune_backgrounds", AsyncMock(side_effect=AssertionError("No prune")))
    monkeypatch.setattr(backgrounds_render, "render_missing", AsyncMock(side_effect=AssertionError("No images")))
    monkeypatch.setattr(backgrounds_render, "render_one", AsyncMock(side_effect=AssertionError("No images")))
    return SimpleNamespace(frames=frames, entities=entities, old=old, apply=apply, ask=ask_mock,
        project=SimpleNamespace(id=4, data_dir=tmp_path), session=session, state=state, jobs=jobs)


@pytest.mark.asyncio
async def test_runtime_all_valid_then_new_codes_no_source_mutation_and_checkpoint_resume(runtime):
    r = runtime
    before = copy.deepcopy([f.attrs for f in r.frames])
    await bg.run_backgrounds(r.session, r.project, node_key="backgrounds", master="{{ЛОКАЦИЯ}} {{ШОТЫ}}")
    assert [f.attrs for f in r.frames] == before
    assert [cards[0]["id"] for cards in r.state.writes] == ["f16", "f17"]
    assert r.old.attrs["archived"] is True
    for call in r.apply.write_scene_attrs.await_args_list:
        patch = call.args[3]
        assert set(patch) == {"фон", "постановка_фонов"}
        assert "кадры" not in patch
    assert r.entities[1].attrs["виды"][0]["id"] == "v01"
    assert r.entities[1].attrs["render_contract"] == "views_2x2"
    r.session.delete.assert_not_awaited()
    r.session.commit.assert_awaited_once()
    assert len(list((r.project.data_dir / "backgrounds-received").glob("*.json"))) == 2
    await bg.run_backgrounds(r.session, r.project, node_key="backgrounds", master="{{ЛОКАЦИЯ}} {{ШОТЫ}}")
    assert r.ask.await_count == 2


@pytest.mark.asyncio
async def test_invalid_second_location_no_live_reads_or_writes_but_valid_checkpoint_preserved(runtime):
    r = runtime
    original = r.ask.side_effect

    async def ask(project, node, prompt, note):
        if prompt == r.jobs[1]["prompt"]:
            return '{"локация":{}}'
        return await original(project, node, prompt, note)

    r.ask.side_effect = ask
    before = copy.deepcopy(r.old.attrs)
    with pytest.raises(RuntimeError):
        await bg.run_backgrounds(r.session, r.project, node_key="backgrounds", master="{{ЛОКАЦИЯ}} {{ШОТЫ}}")
    r.apply.write_entities.assert_not_awaited()
    r.apply.write_scene_attrs.assert_not_awaited()
    r.session.execute.assert_not_awaited()
    r.session.commit.assert_not_awaited()
    assert r.old.attrs == before
    assert len(list((r.project.data_dir / "backgrounds-received").glob("*.json"))) == 1


@pytest.mark.asyncio
async def test_invalid_checkpoint_fails_without_paid_retry(runtime):
    r = runtime
    root = r.project.data_dir / "backgrounds-received"
    root.mkdir()
    job = r.jobs[0]
    (root / f"home-{job['source_key']}.json").write_text(json.dumps({"source_key": "WRONG", "result": answer(job["shots"])}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="checkpoint"):
        await bg.run_backgrounds(r.session, r.project, node_key="backgrounds", master="{{ЛОКАЦИЯ}} {{ШОТЫ}}")
    r.apply.write_entities.assert_not_awaited()
    assert all(call.args[2] != job["prompt"] for call in r.ask.await_args_list)

@pytest.mark.parametrize("change", ["reverse_order", "hold_path", "moving_empty", "moving_wrong_start", "moving_wrong_end", "continuous_empty", "continuous_wrong_end"])
def test_ordered_coverage_and_motion_chains(change):
    shots = bg.build_jobs([frame(count=2)], "{{ШОТЫ}}", ("m", "high"))[0]["shots"]
    payload = answer(shots)
    binding = payload["покрытие"][0]
    if change == "reverse_order":
        payload["покрытие"].reverse()
    elif change == "hold_path":
        binding["путь"] = ["v01"]
    elif change.startswith("moving"):
        shots[0]["камера"]["движение"]["тип"] = "наезд"
        if change != "moving_empty":
            payload["виды"].append({**copy.deepcopy(payload["виды"][0]), "id": "v02"})
            binding["конец"] = "v02"
            binding["путь"] = ["v02", "v02"] if change.endswith("start") else ["v01", "v01"]
    else:
        shots[0]["камера"]["переход_к_следующему"]["тип"] = "непрерывный переход"
        if change.endswith("end"):
            payload["виды"].append({**copy.deepcopy(payload["виды"][0]), "id": "v02"})
            binding["переход"] = ["v01", "v02"]
    assert bg.schema_problems(payload, shots)


def test_moving_path_and_continuous_chain_valid_distinct_views():
    shots = bg.build_jobs([frame(count=2)], "{{ШОТЫ}}", ("m", "high"))[0]["shots"]
    payload = answer(shots)
    for ident in ("v02", "v03"):
        payload["виды"].append({**copy.deepcopy(payload["виды"][0]), "id": ident})
    shots[0]["камера"]["движение"]["тип"] = "наезд"
    shots[0]["камера"]["переход_к_следующему"]["тип"] = "непрерывный переход"
    payload["покрытие"][0].update(конец="v02", путь=["v01", "v02"], переход=["v02", "v03"])
    payload["покрытие"][1].update(начало="v03", конец="v03")
    assert bg.schema_problems(payload, shots) == []


@pytest.mark.parametrize("ids", [["", "S1-K2"], ["S1-K1", "S1-K1"]])
def test_source_ids_empty_duplicate_rejected(ids):
    f = frame(count=2)
    for row, sid in zip(f.attrs["кадры"], ids, strict=True):
        row["id"] = sid
    with pytest.raises(RuntimeError, match="shot_id"):
        bg.build_jobs([f], "{{ШОТЫ}}", ("m", "high"))


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["db_write", "artifact", "commit"])
async def test_publish_failure_rolls_back_and_artifact_precedes_commit(runtime, failure):
    r = runtime
    events = []
    def save(*args, **kwargs):
        events.append("artifact")
        if failure == "artifact":
            raise OSError("disk full")
        return r.project.data_dir / "backgrounds-v2.json"
    async def commit():
        events.append("commit")
        assert events[0] == "artifact"
        if failure == "commit":
            raise RuntimeError("commit failure")
    r.apply.save_artifact.side_effect = save
    r.session.commit.side_effect = commit
    if failure == "db_write":
        r.apply.write_entities.side_effect = RuntimeError("write failure")
    with pytest.raises((RuntimeError, OSError)):
        await bg.run_backgrounds(r.session, r.project, node_key="backgrounds", master="{{ЛОКАЦИЯ}} {{ШОТЫ}}")
    r.session.rollback.assert_awaited_once()
    if failure != "commit":
        r.session.commit.assert_not_awaited()
    assert len(list((r.project.data_dir / "backgrounds-received").glob("*.json"))) == 2


@pytest.mark.asyncio
async def test_v2_render_guard_before_style_and_provider(tmp_path, monkeypatch):
    from app.services.plan_cinema import apply, backgrounds_render
    monkeypatch.setattr(apply, "load_backgrounds", AsyncMock(return_value={"f16": {"render_contract": "individual_views_not_2x2", "background_plan_version": 2}}))
    build = Mock(side_effect=AssertionError("No style/prompt construction"))
    draw = AsyncMock(side_effect=AssertionError("No provider call"))
    monkeypatch.setattr(backgrounds_render, "build_background_prompt", build)
    monkeypatch.setattr(backgrounds_render, "render_one", draw)
    with pytest.raises(ValueError, match="нет принятых видов"):
        await backgrounds_render.render_missing(SimpleNamespace(), SimpleNamespace(id=4, data_dir=tmp_path))
    build.assert_not_called()
    draw.assert_not_awaited()
