import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Base, Frame, Project
from app.web.routers import node_llm

KEY = "n_excel_gpt_pk_scenes"


def payload(event="new event"):
    return {"пункты": [{"код": "P1", "текст": event}], "план_с_номерами": f"P1: {event}",
            "сцены": [{"номер": 1, "id_плана": ["P1"], "место": "new place", "событие": event,
                       "сцена": "new authored scene", "персонажи": ["Иван"], "предметы": [],
                       "примечание": "edited"}]}


@pytest.fixture
async def db(tmp_path, monkeypatch):
    from app.settings import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        p = Project(slug="edited-result", topic="topic preserved", meta={"custom_prompts": {"untouched": "mine"}})
        s.add(p)
        await s.flush()
        s.add(Frame(project_id=p.id, number=1, uuid="original-uuid", meaning="old event", voiceover_text="",
                    attrs={"источник": "pk", "сцена": "old scene", "персонажи": ["Old"]}))
        await s.commit()
        path = p.data_dir / "excel_gpt_uploads" / KEY / "plan_scenes.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(payload("old event")), encoding="utf-8")
        yield s, p, path
    await engine.dispose()


@pytest.mark.asyncio
async def test_saved_artifact_materializes_database_and_metadata_same_version(db):
    s, p, path = db
    text = json.dumps(payload(), ensure_ascii=False)
    response = await node_llm.save_node_llm_document(p, KEY, "file:plan_scenes.json", text, s)
    frame = (await s.execute(select(Frame).where(Frame.project_id == p.id))).scalar_one()
    assert frame.uuid == "original-uuid"
    assert frame.attrs["место"] == "new place"
    assert frame.attrs["сцена"] == "new authored scene"
    assert frame.meaning == "new event"
    assert json.loads(path.read_text(encoding="utf-8")) == payload()
    assert response["backup"] and "old event" in __import__("pathlib").Path(response["backup"]).read_text()
    result = p.meta["gpt_operator_results"][KEY]
    assert result["resultSource"] == "user_edit"
    assert "сцен 1, пунктов 1" in result["replyPreview"]
    assert result["resultPath"] == str(path)
    assert p.meta["excel_gpt_nodes"][KEY]["lastReplyPath"] == str(path)
    assert p.meta["custom_prompts"] == {"untouched": "mine"}
    assert p.topic == "topic preserved"


@pytest.mark.asyncio
async def test_malformed_result_rolls_back_without_replacing_artifact(db):
    s, p, path = db
    old = path.read_bytes()
    bad = payload()
    bad["сцены"][0]["персонажи"] = "wrong type"
    with pytest.raises(HTTPException) as exc:
        await node_llm.save_node_llm_document(p, KEY, "file:plan_scenes.json", json.dumps(bad), s)
    assert exc.value.status_code == 400
    assert path.read_bytes() == old
    frame = (await s.execute(select(Frame))).scalar_one()
    assert frame.attrs["сцена"] == "old scene"


@pytest.mark.asyncio
async def test_commit_failure_restores_file_and_db(db, monkeypatch):
    s, p, path = db
    old = path.read_bytes()
    monkeypatch.setattr(node_llm, "commit_with_retry", AsyncMock(side_effect=RuntimeError("commit failed")))
    with pytest.raises(RuntimeError, match="commit failed"):
        await node_llm.save_node_llm_document(p, KEY, "file:plan_scenes.json", json.dumps(payload()), s)
    assert path.read_bytes() == old
    frame = (await s.execute(select(Frame))).scalar_one()
    assert frame.attrs["сцена"] == "old scene"


@pytest.mark.asyncio
async def test_dialogue_artifact_replaces_deleted_speech_and_updates_existing(db):
    s, p, _ = db
    key = "n_excel_gpt_pk_dialogues"
    frame = (await s.execute(select(Frame))).scalar_one()
    frame.attrs = {**frame.attrs, "речь": {"тип": "монолог", "реплики": [{"кто": "c01", "текст": "old", "эмоция": "тихо"}]}}
    await s.commit()
    path = p.data_dir / "excel_gpt_uploads" / key / "dialogues.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"сцены": []}', encoding="utf-8")
    await node_llm.save_node_llm_document(p, key, "file:dialogues.json", '{"сцены": []}', s)
    await s.refresh(frame)
    assert frame.attrs["речь"] == {"тип": "нет", "реплики": []}


@pytest.mark.asyncio
async def test_table_upload_materializes_all_twenty_authored_scenes(db):
    import io
    from fastapi import UploadFile
    s, p, path = db
    doc = payload()
    doc["сцены"] = [{**payload()["сцены"][0], "номер": n, "место": f"old place {n}"} for n in range(1, 21)]
    path.write_text(json.dumps(doc), encoding="utf-8")
    from app.services.plan_cinema.nodes import _ensure_scene_cells
    await _ensure_scene_cells(s, p, doc["сцены"], doc["сцены"])
    await s.commit()
    # The user's JSON table replaces values through the same upload route used
    # by XLSX: every authored place must reach the DB, not just the file.
    imported = [{**row, "место": f"uploaded place {row['номер']}"} for row in doc["сцены"]]
    file = UploadFile(filename="scenes.json", file=io.BytesIO(json.dumps(imported).encode()))
    result = await node_llm.upload_node_llm_table(p.id, KEY, file=file, doc="file:plan_scenes.json", session=s)
    assert result["saved"]
    frames = (await s.execute(select(Frame).where(Frame.project_id == p.id).order_by(Frame.number))).scalars().all()
    active = [f for f in frames if f.attrs.get("источник") == "pk"]
    assert len(active) == 20
    assert [f.attrs["место"] for f in active] == [f"uploaded place {n}" for n in range(1, 21)]
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert [x["место"] for x in saved["сцены"]] == [f.attrs["место"] for f in active]
    assert "сцен 20" in p.meta["gpt_operator_results"][KEY]["replyPreview"]


@pytest.mark.asyncio
async def test_unsupported_canonical_result_does_not_claim_disk_only_success(db):
    s, p, _ = db
    key = "n_excel_gpt_pk_locations"
    path = p.data_dir / "excel_gpt_uploads" / key / "locations.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"original": true}', encoding="utf-8")
    with pytest.raises(HTTPException) as exc:
        await node_llm.save_node_llm_document(p, key, "file:locations.json", '{"different": true}', s)
    assert exc.value.status_code == 400
    assert json.loads(path.read_text()) == {"original": True}


@pytest.mark.asyncio
async def test_shots_edit_preserves_exact_fields_and_rejects_unknown_target(db):
    s, p, _ = db
    key = "n_excel_gpt_pk_shots"
    path = p.data_dir / "excel_gpt_uploads" / key / "shots.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"ops": []}', encoding="utf-8")
    shots = [{"id": "K1", "model_field": [1, 2], "пространство": {"changes": []}}]
    document = {"ops": [{"frame_uuid": "original-uuid", "fields": {"кадры": shots}}]}
    await node_llm.save_node_llm_document(p, key, "file:shots.json", json.dumps(document), s)
    frame = (await s.execute(select(Frame))).scalar_one()
    assert frame.attrs["кадры"] == shots
    document["ops"][0]["frame_uuid"] = "other-project-uuid"
    with pytest.raises(HTTPException) as exc:
        await node_llm.save_node_llm_document(p, key, "file:shots.json", json.dumps(document), s)
    assert exc.value.status_code == 400
    assert json.loads(path.read_text())["ops"][0]["frame_uuid"] == "original-uuid"
