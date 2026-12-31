"""Accepted work progress, independent of provider request counts and DB locks."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import stat
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def progress_path(project: Any, node_key: str) -> Path:
    digest = hashlib.sha256(node_key.encode()).hexdigest()
    return Path(project.data_dir) / "node-progress" / f"{digest}.json"


def _replace_with_retry(temporary: Path, path: Path, *, attempts: int = 5) -> None:
    """Атомарно заменить файл прогресса, не теряя принятые единицы.

    На Windows ``os.replace`` получает WinError 5, если целевой JSON в этот
    момент открыт на чтение или помечен read-only. Раньше одна такая гонка
    теряла последний срез прогресса: нода уже готова, а UI навсегда видит
    99%. Повторяем коротко; read-only снимаем только с целевого файла.
    """
    last_error: OSError | None = None
    for attempt in range(attempts):
        try:
            os.replace(temporary, path)
            return
        except PermissionError as exc:
            last_error = exc
            try:
                mode = path.stat().st_mode
                if not mode & stat.S_IWRITE:
                    os.chmod(path, mode | stat.S_IWRITE)
            except OSError:
                pass
            if attempt + 1 < attempts:
                time.sleep(0.04 * (attempt + 1))
        except OSError:
            raise
    if last_error is not None:
        raise last_error
    raise OSError(f"cannot replace progress file: {path}")


def _remove_quietly(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


@dataclass
class UnitProgress:
    path: Path
    total: int = 1
    fractions: dict[str, float] = field(default_factory=dict)
    started_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    complete: bool = False
    batched: bool = False
    scope: tuple[int, str] | None = None

    def restore(self) -> None:
        """Only resume accepted units belonging to this exact node execution."""
        if self.scope is None:
            return
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            if saved.get("scope") != list(self.scope):
                return
            total = saved["total"]
            fractions = saved["fractions"]
            if not isinstance(total, int) or total < 0 or not isinstance(fractions, dict):
                return
            accepted = {str(key): float(value) for key, value in fractions.items()}
            if any(not 0 <= value <= 1 for value in accepted.values()):
                return
            self.total = total
            self.fractions = accepted
            self.started_at = saved["started_at"]
            self.batched = bool(saved.get("batched"))
            self.complete = bool(saved.get("complete"))
        except (OSError, ValueError, TypeError, KeyError):
            return

    def save(self) -> None:
        done = min(float(self.total), sum(self.fractions.values()))
        percentage = int(100 * done / self.total) if self.total else 0
        if not self.complete:
            percentage = min(99, percentage)
        payload = {"done": done, "total": self.total, "progress": percentage,
                   "started_at": self.started_at, "complete": self.complete,
                   "scope": self.scope, "fractions": self.fractions, "batched": self.batched}
        temporary = self.path.with_name(f"{self.path.name}.{uuid.uuid4().hex}.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(payload), encoding="utf-8")
            _replace_with_retry(temporary, self.path)
        except OSError:
            _remove_quietly(temporary)
            logger.warning("Cannot persist node progress", exc_info=True)

    def accept(self, root: str, fraction: float = 1.0) -> None:
        self.fractions[root] = max(self.fractions.get(root, 0.0), min(1.0, max(0.0, fraction)))
        self.save()


_tracker: ContextVar[UnitProgress | None] = ContextVar("node_unit_progress", default=None)
_root: ContextVar[str | None] = ContextVar("node_progress_root", default=None)
_adaptive_depth: ContextVar[int] = ContextVar("node_progress_adaptive_depth", default=0)
_partial: ContextVar[bool] = ContextVar("node_progress_partial", default=True)

_HASH_CACHE_LIMIT = 512
_hash_cache: OrderedDict[str, tuple[tuple[int, ...], str]] = OrderedDict()
_hash_cache_lock = threading.Lock()


def _file_signature(stat: os.stat_result) -> tuple[int, ...]:
    return stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns, stat.st_dev, stat.st_ino


def _file_sha256_sync(path: Path) -> str:
    """Cache only stable file versions; concurrent writes must fail closed."""
    key = str(path.resolve())
    signature = _file_signature(path.stat())
    with path.open("rb") as stream:
        opened = _file_signature(os.fstat(stream.fileno()))
        with _hash_cache_lock:
            cached = _hash_cache.get(key)
            if (cached is not None and cached[0] == opened
                    and signature[:2] + signature[3:] == opened[:2] + opened[3:]
                    and signature == _file_signature(path.stat())):
                _hash_cache.move_to_end(key)
                return cached[1]
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        finished = _file_signature(os.fstat(stream.fileno()))
    # Windows path.stat and fstat can expose different ctime semantics.
    if (signature[:2] + signature[3:] != opened[:2] + opened[3:] or opened != finished
            or signature != _file_signature(path.stat())):
        with _hash_cache_lock:
            _hash_cache.pop(key, None)
        raise OSError(f"File changed during image progress validation: {path}")
    with _hash_cache_lock:
        _hash_cache[key] = (opened, digest)
        _hash_cache.move_to_end(key)
        while len(_hash_cache) > _HASH_CACHE_LIMIT:
            _hash_cache.popitem(last=False)
    return digest


async def _file_sha256(path: Path) -> str:
    return await asyncio.to_thread(_file_sha256_sync, path)


@contextmanager
def adaptive_progress() -> Iterator[None]:
    """Only the outer semantic batch owns fractions; nested retries are local."""
    token = _adaptive_depth.set(_adaptive_depth.get() + 1)
    try:
        yield
    finally:
        _adaptive_depth.reset(token)


async def node_progress_scope(session: Any, project: Any, node_key: str) -> tuple[int, str] | None:
    """Read the authoritative execution identity, including an uncommitted start."""
    from app.services.run_sync import resolve_node_run_for_step

    node = await resolve_node_run_for_step(session, project, "excel_gpt", node_key=node_key)
    if node is None or node.started_at is None:
        return None
    return int(node.workflow_run_id), node.started_at.isoformat()


@contextmanager
def track_node_progress(
    project: Any, node_key: str, *, scope: tuple[int, str] | None = None,
) -> Iterator[UnitProgress]:
    path = progress_path(project, node_key)
    current = _tracker.get()
    if current is not None and current.path == path and (scope is None or current.scope == scope):
        yield current
        return
    tracker = UnitProgress(path, scope=scope)
    tracker.restore()
    if scope is not None:
        tracker.started_at = scope[1]
    token = _tracker.set(tracker)
    root_token = _root.set(None)
    depth_token = _adaptive_depth.set(0)
    partial_token = _partial.set(True)
    tracker.save()
    try:
        yield tracker
    finally:
        _partial.reset(partial_token)
        _adaptive_depth.reset(depth_token)
        _root.reset(root_token)
        _tracker.reset(token)


def begin_roots(total: int) -> None:
    tracker = _tracker.get()
    if tracker is not None:
        total = max(0, total)
        if tracker.batched:
            if tracker.total != total:
                raise ValueError("Node progress units changed within one execution")
            return
        tracker.total = total
        tracker.batched = True
        tracker.save()


@contextmanager
def progress_root(key: str, *, partial: bool = True) -> Iterator[None]:
    token = _root.set(key)
    partial_token = _partial.set(partial and _partial.get())
    try:
        yield
    finally:
        _partial.reset(partial_token)
        _root.reset(token)


def accept_root(key: str) -> None:
    tracker = _tracker.get()
    if tracker is not None:
        tracker.accept(key)


def accepted_fraction(done: int, total: int) -> None:
    tracker = _tracker.get()
    root = _root.get()
    if tracker is not None and root is not None and _partial.get() and total > 0 and _adaptive_depth.get() <= 1:
        tracker.accept(root, done / total)


def finish_progress(tracker: UnitProgress) -> None:
    if not tracker.batched:
        tracker.accept("0")
    tracker.complete = True
    tracker.save()


def saved_progress(project: Any, node: Any) -> dict[str, Any] | None:
    status = str(getattr(node.status, "value", node.status))
    if status in {"pending", "queued", "skipped"}:
        return None
    try:
        payload = json.loads(progress_path(project, node.node_key).read_text(encoding="utf-8"))
        started = getattr(node, "started_at", None)
        scope = payload.get("scope")
        run_id = getattr(node, "workflow_run_id", None)
        if scope is not None and (not isinstance(scope, list) or len(scope) != 2):
            return None
        if scope and run_id is not None and scope[0] != run_id:
            return None
        if started and datetime.fromisoformat(payload["started_at"]) < started.replace(tzinfo=None):
            return None
        if not isinstance(payload.get("total"), int) or payload["total"] < 0:
            return None
        if not isinstance(payload.get("done"), (int, float)):
            return None
        payload["progress"] = max(0, min(100, int(payload["progress"])))
        return payload
    except (OSError, ValueError, TypeError, KeyError):
        return None


async def project_run_progress(session: Any, project: Any, run: Any) -> Any:
    """Project a DTO: polling must never dirty ORM rows or overwrite worker state."""
    from app.web.schemas import WorkflowRunDetail

    detail = WorkflowRunDetail.model_validate(run)
    originals = {node.node_key: node for node in run.node_runs}
    for node in detail.node_runs:
        saved = saved_progress(project, originals[node.node_key])
        if saved is not None:
            node.progress = saved["progress"]
            node.meta = {**node.meta, "unit_progress": saved}
    from app.services.plan_cinema.nodes import plan_cinema_node_kind

    shots_nodes = [node for node in detail.node_runs
                   if plan_cinema_node_kind(node.node_key) == "shots" and node.status != "skipped"]
    if shots_nodes:
        from app.services.plan_cinema.apply import load_scenes

        scenes = await load_scenes(session, project)
        total = len(scenes)
        done = sum(isinstance((frame.attrs or {}).get("кадры"), list)
                   and bool((frame.attrs or {}).get("кадры")) for frame in scenes)
        if total:
            for node in shots_nodes:
                node.progress = min(99 if node.status == "running" else 100, int(100 * done / total))
                node.progress_text = f"Принято сцен: {done}/{total}"
                node.meta = {**node.meta, "unit_progress": {
                    "done": done, "total": total, "kind": "accepted_shots_scenes"}}
    # Раньше здесь для каждой из 26 нод отдельно перечитывались все кадры и
    # артефакты проекта. На 342 кадрах это 5-6 полных сериализаций JSON на один
    # опрос /run — 8-15 секунд, поэтому UI не успевал получить done и залипал на
    # 99% «Принято предметов». Читаем входы один раз и раздаём всем нодам.
    media_nodes = _relevant_media_nodes(detail.node_runs)
    media_frames = None
    media_artifacts = None
    if media_nodes:
        from sqlalchemy import select

        from app.models import Artifact, Frame
        from app.services.db_v2 import frame_is_archived

        media_frames = [frame for frame in (await session.scalars(
            select(Frame).where(Frame.project_id == project.id)
            .execution_options(populate_existing=True))).all() if not frame_is_archived(frame)]
        media_artifacts = list((await session.scalars(select(Artifact).where(Artifact.project_id == project.id)
            .execution_options(populate_existing=True))).all())
    for node in detail.node_runs:
        try:
            await _media_progress(
                session,
                project,
                detail.model_copy(update={"node_runs": [node]}),
                frames=media_frames,
                artifacts=media_artifacts,
                fast_images=True,
            )
        except Exception:
            # One malformed media registry must not suppress other node types.
            logger.warning("Cannot project media progress for %s", node.node_key, exc_info=True)
    return detail


def _relevant_media_nodes(nodes: Any) -> list[Any]:
    return [node for node in nodes
            if node.node_type in {"hero", "items", "locations", "backgrounds", "images", "videos"}
            and node.status != "skipped"
            and (node.node_type == "images" or node.status not in {"pending", "queued"})]


def _fast_image_progress(project: Any, cards: Any, artifacts: Any) -> tuple[int, int]:
    """Лёгкий счёт принятых рендеров для опроса /run.

    Не перепроверяет fingerprint/эталоны: это делает render_v2_project перед
    переводом ноды в images_ready. Здесь важна дешёвая проекция для UI.
    """
    from app.models import ArtifactKind
    from app.services.plan_cinema.shots_render import end_shot_id, shot_path

    by_id = {str(card["id"]): card for _, card in cards
             if (card.get("image_prompt") or {}).get("status") != "skipped_unsupported_layout"}
    by_shot: dict[str, set[Path]] = {}
    for artifact in artifacts:
        if artifact.kind != ArtifactKind.scene_image or not _ready_file(artifact.path):
            continue
        meta = artifact.meta or {}
        shot_id = meta.get("shot_id")
        if not shot_id:
            continue
        try:
            by_shot.setdefault(str(shot_id), set()).add(Path(artifact.path).resolve())
        except OSError:
            continue
    done = 0
    total = len(by_id)
    for key, card in by_id.items():
        output = shot_path(project, key)
        if _ready_file(output):
            try:
                if output.resolve() in by_shot.get(key, set()):
                    done += 1
            except OSError:
                pass
        contract = card.get("image_prompt") or {}
        if contract.get("status") != "ready" or not isinstance(contract.get("end"), dict):
            continue
        total += 1
        output = shot_path(project, end_shot_id(key))
        if _ready_file(output):
            try:
                if output.resolve() in by_shot.get(str(end_shot_id(key)), set()):
                    done += 1
            except OSError:
                pass
    return done, total


async def _media_progress(
    session: Any,
    project: Any,
    detail: Any,
    *,
    frames: list[Any] | None = None,
    artifacts: list[Any] | None = None,
    fast_images: bool = False,
) -> None:
    from sqlalchemy import select

    from app.models import Artifact, ArtifactKind, Frame
    from app.services.db_v2 import frame_is_archived

    relevant = _relevant_media_nodes(detail.node_runs)
    if not relevant:
        return
    if frames is None:
        frames = [frame for frame in (await session.scalars(
            select(Frame).where(Frame.project_id == project.id)
            .execution_options(populate_existing=True))).all() if not frame_is_archived(frame)]
    if artifacts is None:
        artifacts = list((await session.scalars(select(Artifact).where(Artifact.project_id == project.id)
            .execution_options(populate_existing=True))).all())
    for node in relevant:
        done = total = 0
        if node.node_type == "hero":
            from app.services.plan_cinema.apply import load_characters
            characters = await load_characters(session, project)
            if characters:
                total = len(characters)
                codes = _character_codes(characters)
                total = len(codes)
                done = sum(_ready_file(Path(project.data_dir) / "characters" / f"{code.lower()}.png")
                           for code in codes)
            else:
                targets = _variation_pairs(max(1, int(project.hero_count or 1)),
                                           getattr(project, "hero_variations", None))
                total = len(targets)
                done = _ready_reference_pairs(artifacts, ArtifactKind.hero_reference, "hero_index", targets)
        elif node.node_type == "items":
            descriptions = project.item_descriptions or []
            targets = _variation_pairs(len(descriptions), getattr(project, "item_variations", None))
            total = len(targets)
            ready_pairs = _ready_reference_pair_set(
                artifacts, ArtifactKind.item_reference, "item_index", targets
            )
            # Шаг «Предметы» считает готовым и файл на диске, даже если строки
            # артефакта нет (STOP посреди шага, откат транзакции). Прогресс
            # должен видеть те же предметы, иначе он навсегда застревает на 0.
            ready_pairs |= _ready_item_files(project, targets)
            done = len(ready_pairs)
        elif node.node_type == "locations":
            from app.services.plan_cinema.locations_render import gallery
            gallery_data = await gallery(session, project)
            total, done = gallery_data["total"], gallery_data["selected_ready"]
        elif node.node_type == "backgrounds":
            from app.services.plan_cinema import apply
            from app.services.plan_cinema.background_sheets import expand_sheets
            from app.services.plan_cinema.backgrounds_render import background_path
            rows = expand_sheets(await apply.load_backgrounds(session, project))
            total = len(rows)
            done = sum(_ready_file(background_path(project, code)) for code in rows)
        elif node.node_type == "images":
            from app.services.plan_cinema.shots_render import iter_shot_cards
            cards = iter_shot_cards(frames)
            if cards:
                if fast_images:
                    # /run опрашивается несколько раз в секунду; полная проверка
                    # fingerprint и эталонов на каждые 342 карточки занимала до
                    # 40 секунд и не давала UI увидеть завершение. Для проекции
                    # прогресса считаем артефакты отрисовщика; финальную приёмку
                    # делает render_v2_project перед images_ready.
                    done, total = _fast_image_progress(project, cards, artifacts)
                else:
                    from app.models import Entity
                    entities = list((await session.scalars(select(Entity).where(Entity.project_id == project.id)
                        .execution_options(populate_existing=True))).all())
                    from app.services.plan_cinema.image_prompts_v2 import _clean
                    scene_keys = ("кадры", "начальное_состояние", "конечное_состояние",
                                  "паспорт_локации", "постановка_фонов")
                    entity_keys = ("id", "code", "имя", "внешность", "одежда", "правила",
                                   "background_plan_version", "location_id", "source_key",
                                   "camera_source_keys", "виды", "покрытие")
                    inputs = {"scenes": [(frame.id, _clean({key: (frame.attrs or {}).get(key)
                                                           for key in scene_keys})) for frame in frames],
                              "entities": [(entity.type, entity.code, _clean({key: (entity.attrs or {}).get(key)
                                                                             for key in entity_keys}))
                                           for entity in entities]}
                    done, total = await _accepted_image_progress(session, project, node, cards, artifacts, inputs)
            else:
                total = len(frames)
                done = _ready_frames(project, frames, artifacts, ArtifactKind.scene_image, video=False)
        else:
            total = len(frames)
            done = _ready_frames(project, frames, artifacts, ArtifactKind.scene_video, video=True)
        if total or node.node_type == "images":
            limit = 100 if node.node_type == "images" or node.status == "done" else 99
            node.progress = min(limit, int(100 * done / total)) if total else 0
            node.meta = {**node.meta, "unit_progress": {"done": done, "total": total, "kind": "media"}}
            if node.node_type == "images":
                node.progress_text = f"Принято изображений: {done}/{total}"
            if node.node_type == "items":
                node.progress_text = f"Принято предметов: {done}/{total}"


async def _accepted_image_progress(session: Any, project: Any, node: Any,
                                   cards: Any, artifacts: Any, inputs: Any = None) -> tuple[int, int]:
    """Count accepted shot identities, retaining validation across transient resolver failures."""
    from copy import deepcopy

    from app.models import ArtifactKind
    from app.services.plan_cinema.image_prompt_refs_v2 import resolve_card_refs
    from app.services.plan_cinema.shots_render import end_shot_id, shot_path

    # Reference resolution refreshes ORM objects. Freeze the denominator before any await.
    by_id = {str(card["id"]): deepcopy(card) for _, card in cards
             if (card.get("image_prompt") or {}).get("status") != "skipped_unsupported_layout"}
    from app.services.plan_cinema.image_prompts_v2 import _clean

    semantic_cards = {key: {"source": _clean(card), "prompt": card.get("image_prompt")}
                      for key, card in by_id.items()}
    material = {"started_at": str(getattr(node, "started_at", None)), "cards": semantic_cards, "inputs": inputs}
    scope = hashlib.sha256(json.dumps(material, sort_keys=True, default=str,
                                     ensure_ascii=False).encode()).hexdigest()
    path = progress_path(project, node.node_key).with_suffix(".images.json")
    try:
        saved = json.loads(await asyncio.to_thread(path.read_text, encoding="utf-8"))
        accepted = saved.get("accepted", {}) if saved.get("scope") == scope else {}
        if not isinstance(accepted, dict):
            accepted = {}
    except (OSError, ValueError, TypeError):
        accepted = {}
    ready: dict[str, dict[str, Any]] = {}
    for key, card in by_id.items():
        output = shot_path(project, key)
        if not await asyncio.to_thread(_ready_file, output):
            continue
        try:
            output_hash = await _file_sha256(output)
        except (OSError, ValueError):
            continue
        resolved_output = await asyncio.to_thread(output.resolve)
        matching = []
        for art in artifacts:
            if art.kind != ArtifactKind.scene_image or (art.meta or {}).get("shot_id") != key:
                continue
            if await asyncio.to_thread(Path(art.path or "").resolve) == resolved_output:
                matching.append(art)
        if not matching:
            continue
        previous = accepted.get(key)
        artifact = next((art for art in matching if isinstance(previous, dict)
                         and (art.meta or {}).get("fingerprint") == previous.get("fingerprint")), matching[0])
        meta = artifact.meta or {}
        if "image_prompt" not in card:
            # A generated file alone is not acceptance; require the renderer's artifact.
            ready[key] = {"fingerprint": meta.get("fingerprint"), "refs": {}}
            continue
        previous = accepted.get(key)
        if (isinstance(previous, dict) and previous.get("fingerprint") == meta.get("fingerprint")
                and previous.get("source_fingerprint") == meta.get("source_fingerprint")
                and previous.get("output_sha256") == output_hash
                and await asyncio.to_thread(_image_reference_hashes, previous.get("refs"))):
            ready[key] = previous
            continue
        try:
            resolved = await resolve_card_refs(session, project, card)
            current = next((art for art in matching
                            if (art.meta or {}).get("fingerprint") == resolved.fingerprint), None)
            if current is None:
                continue
            meta = current.meta or {}
            refs = {str(ref): await _file_sha256(ref) for ref in resolved.refs}
            ready[key] = {"fingerprint": resolved.fingerprint,
                          "source_fingerprint": meta.get("source_fingerprint"),
                          "output_sha256": output_hash, "refs": refs}
        except (ValueError, RuntimeError, OSError):
            continue
    end_total = 0
    end_done = 0
    for key, card in by_id.items():
        contract = card.get("image_prompt") or {}
        if contract.get("status") != "ready" or not isinstance(contract.get("end"), dict):
            continue
        end_total += 1
        end_id = end_shot_id(key)
        output = shot_path(project, end_id)
        if not await asyncio.to_thread(_ready_file, output):
            continue
        resolved_output = await asyncio.to_thread(output.resolve)
        for art in artifacts:
            if art.kind != ArtifactKind.scene_image or (art.meta or {}).get("shot_id") != end_id:
                continue
            if await asyncio.to_thread(Path(art.path or "").resolve) == resolved_output:
                end_done += 1
                break
    total = len(by_id) + end_total
    payload = {"scope": scope, "accepted": ready, "total": total}
    await asyncio.to_thread(_save_image_progress, path, payload)
    return len(ready) + end_done, total


def _save_image_progress(path: Path, payload: Any) -> None:
    temporary = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        _replace_with_retry(temporary, path)
    except OSError:
        _remove_quietly(temporary)
        logger.warning("Cannot persist accepted image identities", exc_info=True)


def _image_reference_hashes(refs: Any) -> bool:
    if not isinstance(refs, dict):
        return False
    try:
        return all(_file_sha256_sync(Path(path)) == digest
                   for path, digest in refs.items())
    except (OSError, ValueError):
        return False


def _character_codes(characters: Any) -> set[str]:
    rows = characters.keys() if isinstance(characters, dict) else characters
    return {str(row.get("id") or row.get("code") or "").strip() if isinstance(row, dict)
            else str(row).strip() for row in rows} - {""}


def _variation_pairs(count: int, variations: Any) -> set[tuple[int, int]]:
    result: set[tuple[int, int]] = set()
    for index in range(1, count + 1):
        try:
            size = max(1, min(5, int((variations or [])[index - 1] or 1)))
        except (IndexError, TypeError, ValueError):
            size = 1
        result.update((index, variation) for variation in range(1, size + 1))
    return result


def _ready_reference_pair_set(artifacts: Any, kind: Any, index_key: str,
                              targets: set[tuple[int, int]]) -> set[tuple[int, int]]:
    ready = set()
    for artifact in artifacts:
        if artifact.kind != kind or not _ready_file(artifact.path):
            continue
        meta = artifact.meta or {}
        raw_index = meta.get(index_key)
        if raw_index is None:
            continue
        try:
            pair = (int(raw_index), int(meta.get("variation_index") or 1))
        except (TypeError, ValueError):
            continue
        if pair in targets:
            ready.add(pair)
    return ready


def _ready_reference_pairs(artifacts: Any, kind: Any, index_key: str,
                           targets: set[tuple[int, int]]) -> int:
    return len(_ready_reference_pair_set(artifacts, kind, index_key, targets))


def _ready_item_files(project: Any, targets: set[tuple[int, int]]) -> set[tuple[int, int]]:
    """Готовые файлы предметов (predmetN_*.png) без строки артефакта."""
    directory = Path(project.data_dir) / "items"
    if not directory.is_dir():
        return set()
    ready = set()
    for path in directory.glob("predmet*.*"):
        if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
            continue
        if not _ready_file(path):
            continue
        number = path.stem[len("predmet"):].split("_", 1)[0]
        if not number.isdigit():
            continue
        pair = (int(number), 1)
        if pair in targets:
            ready.add(pair)
    return ready


def _ready_frames(project: Any, frames: Any, artifacts: Any, kind: Any, *, video: bool) -> int:
    ready = {artifact.frame_id for artifact in artifacts
             if artifact.kind == kind and _ready_file(artifact.path)}
    directory = Path(project.data_dir) / ("videos" if video else "scenes")
    prefix, suffix = ("clip", "mp4") if video else ("frame", "png")
    return sum(frame.id in ready or any(_ready_file(path) for path in
               directory.glob(f"{prefix}_{frame.number:03d}_*.{suffix}")
               if "_s2_" not in path.name) for frame in frames)


def _ready_file(path: Any) -> bool:
    try:
        candidate = Path(path)
        return candidate.is_file() and candidate.stat().st_size > 32
    except (OSError, TypeError, ValueError):
        return False
