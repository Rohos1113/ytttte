"""Child backgrounds of the Locations image node: cards, ancestors, real refs, stale."""
from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from PIL import Image
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Base, Entity, Frame, Project, ProjectStatus
from app.services import outsee_retry
from app.services.plan_cinema import location_card_actions as actions
from app.services.plan_cinema import locations_render as locations
from app.services.plan_cinema import backgrounds_render


def png(size: tuple[int, int] = (90, 160)) -> bytes:
    stream = BytesIO()
    Image.new("RGB", size, "brown").save(stream, format="PNG")
    return stream.getvalue()


ROOT_CODE = "loc_ruins"
ROOT_CARD = "f16"
STREET = "loc_ruins__street"
GALLERY = "loc_ruins__gallery"
LOCK = "loc_ruins__gallery__north_lock"


def logic_payload() -> dict:
    return {
        "код_локации": ROOT_CODE,
        "дочерние_фоны": [
            {"код": STREET, "название": "улица", "родитель": ROOT_CODE, "что_видно": "обгоревшие каркасы и лестницы"},
            {"код": GALLERY, "название": "поперечная галерея", "родитель": ROOT_CODE, "что_видно": "красные светильники и скамьи"},
            {"код": LOCK, "название": "северный затвор", "родитель": GALLERY, "что_видно": "стальной затвор в глубине галереи"},
        ],
    }


@pytest_asyncio.fixture
async def node(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(Project, "data_dir", property(lambda self: tmp_path / "project"))
    monkeypatch.setattr(backgrounds_render, "project_style", lambda project: ("test", "STYLE", "test"))
    async with factory() as session:
        project = Project(
            slug="children", topic="test", hero_mode="full_auto",
            status=ProjectStatus.enrich_1_ready, image_generator="gpt_image_2",
            aspect_ratio="3_2", image_resolution="1k", image_quality="low",
            meta={"auto_mode": False},
        )
        session.add(project)
        await session.flush()
        attrs = {
            "background_plan_version": 2, "location_id": ROOT_CODE, "source_key": "src-root",
            "место": "руины Истваана", "описание": "root description", "промт": "ROOT CANON",
            "виды": [{"id": "v01", "промт": "ROOT VIEW"}],
        }
        session.add(Entity(project_id=project.id, type="background", code=ROOT_CARD, name=attrs["место"], attrs=attrs))
        root = project.data_dir / "excel_gpt_uploads/n_excel_gpt_pk_backgrounds/backgrounds-v2.json"
        root.parent.mkdir(parents=True)
        root.write_text(json.dumps({"локации": [{
            "фон": ROOT_CARD, "location_id": ROOT_CODE, "source_key": "src-root",
            "паспорт": {"id": ROOT_CODE, "description": "fixed root geometry"},
            "result": {"локация": {"промт": "ROOT CANON"}, "виды": attrs["виды"]},
        }]}), encoding="utf-8")
        for number in (13, 14):
            session.add(Frame(
                project_id=project.id, number=number, uuid=f"scene-{number}", voiceover_text="",
                attrs={"источник": "pk", "фон": ROOT_CARD, "логика_сцены": logic_payload()},
            ))
        await session.commit()
        yield SimpleNamespace(session=session, project=project, factory=factory)
    await engine.dispose()


def fake_generator(monkeypatch):
    calls: list[dict] = []

    async def generate(*args, **kwargs):
        out_path = Path(kwargs["out_path"])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(png())
        calls.append({
            "prompt": kwargs.get("prompt") or "",
            "refs": [Path(p) for p in (kwargs.get("reference_image") or [])],
        })
        return SimpleNamespace(file_path=out_path)

    monkeypatch.setattr(outsee_retry, "generate_image_with_retries", generate)
    return calls


@pytest.mark.asyncio
async def test_load_locations_builds_child_cards_and_two_level_ancestor_chain(node):
    cards = await locations.load_locations(node.session, node.project)
    assert ROOT_CODE not in cards  # root cards stay keyed by their background code
    assert ROOT_CARD in cards and not cards[ROOT_CARD].get("child")
    gallery = cards[GALLERY]
    assert gallery["child"] is True and gallery["child_code"] == GALLERY
    assert gallery["parent"] == ROOT_CODE and gallery["parent_name"] == "руины Истваана"
    assert gallery["ancestors"] == [ROOT_CODE]
    assert gallery["scene_numbers"] == [13, 14]
    # Child points at the ROOT passport id so direct-shot manifests match passport_локации.id.
    assert gallery["location_id"] == ROOT_CODE
    assert gallery["root_card_code"] == ROOT_CARD
    lock = cards[LOCK]
    assert lock["parent"] == GALLERY
    assert lock["ancestors"] == [ROOT_CODE, GALLERY]
    assert [row["code"] for row in lock["ancestor_cards"]] == [ROOT_CODE, GALLERY]
    assert [row["card_key"] for row in lock["ancestor_cards"]] == [ROOT_CARD, GALLERY]
    spec = locations.location_spec(node.project, gallery)
    assert spec["child"] is True and spec["location_code"] == GALLERY
    assert spec["location_id"] == ROOT_CODE
    assert "TARGET: дочерний фон «поперечная галерея»" in spec["prompt"]
    assert "ATTACHED REFERENCE IMAGES" in spec["prompt"]

    gallery_data = await locations.gallery(node.session, node.project)
    item = next(row for row in gallery_data["items"] if row["code"] == GALLERY)
    assert item["child"] is True and item["parent_name"] == "руины Истваана"
    assert gallery_data["locations"] == 1 and gallery_data["children"] == 3
    # No root reference yet → child is visibly blocked instead of silently using text.
    assert item["blocked"] is True and ROOT_CODE in (item["blocked_reason"] or "")


@pytest.mark.asyncio
async def test_envelope_logic_payload_from_attrs_and_artifact_is_unwrapped(node):
    """The real new logic writes {"сцены": [one scene], ...}; children must not vanish."""
    from sqlalchemy import select

    frames = (await node.session.execute(select(Frame).where(Frame.project_id == node.project.id))).scalars().all()
    for frame in frames:
        if frame.number == 13:
            # Envelope in attrs (as the new logic node stores it).
            frame.attrs = {"источник": "pk", "фон": ROOT_CARD,
                           "логика_сцены": {"натянуто": [], "нужно": [], "сцены": [logic_payload()]}}
        else:
            # Other scene without logic; artifact supplies it instead.
            frame.attrs = {"источник": "pk", "фон": ROOT_CARD}
    await node.session.commit()

    cards = await locations.load_locations(node.session, node.project)
    assert {STREET, GALLERY, LOCK}.issubset(cards)
    assert cards[GALLERY]["scene_numbers"] == [13]
    assert cards[LOCK]["ancestors"] == [ROOT_CODE, GALLERY]

    # Artifact path: no per-scene attrs, only {"сцены": {"13": envelope}}.
    for frame in frames:
        frame.attrs = {"источник": "pk", "фон": ROOT_CARD}
    await node.session.commit()
    artifact = node.project.data_dir / "excel_gpt_uploads/pk_logic/scene_logic.json"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text(json.dumps({"сцены": {"13": {"сцены": [logic_payload()], "натянуто": []}}}), encoding="utf-8")
    cards = await locations.load_locations(node.session, node.project)
    assert {STREET, GALLERY, LOCK}.issubset(cards)
    assert cards[GALLERY]["scene_numbers"] == [13]
    assert cards[LOCK]["ancestors"] == [ROOT_CODE, GALLERY]


@pytest.mark.asyncio
async def test_children_only_run_uses_real_ancestor_refs_in_root_to_parent_order(node, monkeypatch):
    calls = fake_generator(monkeypatch)
    rendered, skipped = await locations.render_missing(node.session, node.project, only=[ROOT_CARD])
    assert (rendered, skipped) == (1, 0)
    root_attrs = (await locations.load_locations(node.session, node.project))[ROOT_CARD]
    root_spec = locations.location_spec(node.project, root_attrs)
    root_ref = locations._matching_reference(root_spec, node.project)
    assert root_ref is not None
    calls.clear()

    # Only the two child codes are requested: root is a reference, never regenerated.
    rendered, skipped = await locations.render_missing(
        node.session, node.project, only=[GALLERY, LOCK], children_only=True,
    )
    assert (rendered, skipped) == (2, 0)
    assert len(calls) == 2
    gallery_call = next(call for call in calls if "поперечная галерея" in call["prompt"])
    lock_call = next(call for call in calls if "северный затвор" in call["prompt"])
    assert "SAME physical location" in gallery_call["prompt"]
    assert gallery_call["prompt"].count("ATTACHED REFERENCE IMAGES") == 1
    assert gallery_call["refs"] == [Path(root_ref["path"])]
    # Two-level chain: root first, then immediate parent (the already generated gallery).
    gallery_spec = locations.location_spec(node.project, (await locations.load_locations(node.session, node.project))[GALLERY])
    gallery_ref = locations._matching_reference(gallery_spec, node.project)
    assert gallery_ref is not None
    assert lock_call["refs"] == [Path(root_ref["path"]), Path(gallery_ref["path"])]
    # Parents were not redrawn by the selective run: f16 still has its original manifest.
    assert root_ref["path"] == str(Path(root_ref["path"]))
    cards = await locations.load_locations(node.session, node.project)
    root_again = locations._matching_reference(locations.location_spec(node.project, cards[ROOT_CARD]), node.project)
    assert root_again is not None and root_again["path"] == root_ref["path"]
    data = await locations.gallery(node.session, node.project)
    assert data["children_ready"] == 2  # gallery + nested lock; street was not requested
    assert data["children_blocked"] == 0


@pytest.mark.asyncio
async def test_child_is_blocked_without_ready_ancestor_and_provider_is_not_called(node, monkeypatch):
    calls = fake_generator(monkeypatch)
    # No root reference exists yet.
    rendered, skipped = await locations.render_missing(
        node.session, node.project, only=[STREET], children_only=True,
    )
    assert (rendered, skipped) == (0, 0)
    assert calls == []  # fail closed: no text-only / single-parent generation
    failures = (node.project.meta or {}).get("location_render_failures") or {}
    assert STREET in (failures.get("codes") or [])
    assert "предка" in (failures.get("errors") or {}).get(STREET, "")
    data = await locations.gallery(node.session, node.project)
    street = next(row for row in data["items"] if row["code"] == STREET)
    assert street["blocked"] is True and "Нет готового референса предка" in (street["blocked_reason"] or "")
    topdown = node.project.data_dir / "backgrounds/topdown"
    assert not list(topdown.glob(f"{STREET}-*.json")) if topdown.is_dir() else True


@pytest.mark.asyncio
async def test_pending_child_selection_is_consumed_by_regular_render_missing(node, monkeypatch):
    calls = fake_generator(monkeypatch)
    await locations.render_missing(node.session, node.project, only=[ROOT_CARD])
    calls.clear()
    meta = dict(node.project.meta or {})
    meta["locations_children_run"] = {"codes": [STREET], "requested_at": "now"}
    node.project.meta = meta
    await node.session.commit()
    rendered, skipped = await locations.render_missing(node.session, node.project)
    assert (rendered, skipped) == (1, 0)
    assert len(calls) == 1 and "улица" in calls[0]["prompt"]
    assert "locations_children_run" not in (node.project.meta or {})
    # A following full run is no longer restricted to the pending child selection.
    gallery_calls = len(calls)
    await locations.render_missing(node.session, node.project)
    assert len(calls) > gallery_calls


@pytest.mark.asyncio
async def test_changed_root_reference_makes_child_stale(node, monkeypatch):
    fake_generator(monkeypatch)
    await locations.render_missing(node.session, node.project, only=[ROOT_CARD])
    await locations.render_missing(node.session, node.project, only=[GALLERY], children_only=True)
    data = await locations.gallery(node.session, node.project)
    gallery = next(row for row in data["items"] if row["code"] == GALLERY)
    assert gallery["exists"] and not gallery["stale"]
    assert (await locations.load_locations(node.session, node.project))[GALLERY]["child"] is True

    # Repaint the root with a new prompt → new manifest/key. The old child is stale.
    from sqlalchemy.orm.attributes import flag_modified
    root_spec = locations.location_spec(node.project, (await locations.load_locations(node.session, node.project))[ROOT_CARD])
    meta = dict(node.project.meta or {})
    meta["location_card_overrides"] = {ROOT_CARD: {"prompt": root_spec["prompt"] + " ROOT REVISION TWO."}}
    node.project.meta = meta
    flag_modified(node.project, "meta")
    await node.session.commit()
    await locations.render_missing(node.session, node.project, only=[ROOT_CARD])
    data = await locations.gallery(node.session, node.project)
    gallery = next(row for row in data["items"] if row["code"] == GALLERY)
    assert gallery["stale"] is True
    assert "предков" in (gallery["stale_reason"] or "") or "промпт" in (gallery["stale_reason"] or "")
    # Re-running only the stale child repaints it against the new root, not the root itself.
    calls = fake_generator(monkeypatch)
    rendered, _ = await locations.render_missing(node.session, node.project, only=[GALLERY], children_only=True)
    assert rendered == 1 and len(calls) == 1
    data = await locations.gallery(node.session, node.project)
    gallery = next(row for row in data["items"] if row["code"] == GALLERY)
    assert gallery["stale"] is False and gallery["current_settings_match"] is True
