"""Camera-aware background planning; immutable shots, no image generation or deletion."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.models import Entity

_HEADER = "# Агент: фоны — backgrounds-v2"
_CARD = {"описание", "свет", "время", "промт"}
_VIEW = {"id", "название", "состояние", "камера", "описание", "промт", "основание"}
_CAMERA = {"положение", "высота", "направление", "крупность"}
_BINDING = {"shot_id", "начало", "конец", "путь", "переход", "обоснование"}


def schema_problems(payload: Any, shots: list[dict[str, Any]]) -> list[str]:
    """Structural coverage only. A human/subagent evaluates set geometry after the run."""
    if not isinstance(payload, dict) or set(payload) != {"локация", "виды", "покрытие"}:
        return ["Фоны: нужны локация, виды, покрытие"]
    issues: list[str] = []

    def text_object(value: Any, keys: set[str], label: str) -> None:
        if not isinstance(value, dict) or set(value) != keys:
            issues.append(label + ": неверные поля")
        elif any(not isinstance(value[k], str) or not value[k].strip() for k in keys):
            issues.append(label + ": нужны непустые строки")

    text_object(payload["локация"], _CARD, "локация")
    if not isinstance(payload["виды"], list) or not payload["виды"]:
        return issues + ["виды: нужен непустой список"]
    view_ids: list[str] = []
    for view in payload["виды"]:
        if not isinstance(view, dict) or set(view) != _VIEW:
            issues.append("вид: неверные поля")
            continue
        text_object({k: v for k, v in view.items() if k != "камера"}, _VIEW - {"камера"}, "вид")
        text_object(view["камера"], _CAMERA, "вид камера")
        if not isinstance(view["id"], str) or not re.fullmatch(r"v\d{2,}", view["id"]):
            issues.append("вид: id должен быть v01…")
        else:
            view_ids.append(view["id"])
    if len(view_ids) != len(set(view_ids)):
        issues.append("виды: повтор id")
    if not isinstance(payload["покрытие"], list):
        return issues + ["покрытие: нужен список"]
    ids, used = [], set()
    source = {shot["shot_id"]: shot for shot in shots}
    for binding in payload["покрытие"]:
        if not isinstance(binding, dict) or set(binding) != _BINDING:
            issues.append("покрытие: неверные поля")
            continue
        text_object({k: v for k, v in binding.items() if k not in {"путь", "переход"}},
                    _BINDING - {"путь", "переход"}, "покрытие")
        sid = binding["shot_id"]
        if not isinstance(sid, str):
            issues.append("покрытие: shot_id должен быть строкой")
            continue
        ids.append(sid)
        references = [binding["начало"], binding["конец"]]
        for key in ("путь", "переход"):
            values = binding[key]
            if not isinstance(values, list) or any(not isinstance(v, str) for v in values):
                issues.append(f"{sid}: {key} должен быть списком id видов")
            else:
                references.extend(values)
        for ref in references:
            if not isinstance(ref, str) or ref not in view_ids:
                issues.append(f"{sid}: неизвестный вид {ref!r}")
            else:
                used.add(ref)
        shot = source.get(sid)
        if shot:
            camera = shot["камера"]
            path = binding["путь"]
            if camera["движение"]["тип"] == "удержание позиции":
                if path:
                    issues.append(f"{sid}: у удержания позиции путь камеры должен быть пустым")
            elif isinstance(path, list) and (not path or path[0] != binding["начало"] or path[-1] != binding["конец"]):
                issues.append(f"{sid}: путь должен связывать начальный и конечный виды движения")
            if camera["переход_к_следующему"]["тип"] != "непрерывный переход" and binding["переход"]:
                issues.append(f"{sid}: дополнительные виды стыка допустимы только для непрерывного перехода")
    expected = [shot["shot_id"] for shot in shots]
    if ids != expected:
        issues.append("покрытие: каждый исходный shot_id нужен ровно один раз в исходном порядке")
    bindings = {b["shot_id"]: b for b in payload["покрытие"] if isinstance(b, dict) and isinstance(b.get("shot_id"), str)}
    for sid, shot in source.items():
        link = shot["камера"]["переход_к_следующему"]
        binding = bindings.get(sid)
        if binding is None or link["тип"] != "непрерывный переход":
            continue
        following = bindings.get(link["shot_id"])
        chain = binding.get("переход")
        if following is None or not isinstance(chain, list) or not chain:
            issues.append(f"{sid}: непрерывному стыку нужны виды от конца шота к началу следующего")
        elif chain[0] != binding.get("конец") or chain[-1] != following.get("начало"):
            issues.append(f"{sid}: цепочка стыка не связывает две назначенные камеры")
    if used != set(view_ids):
        issues.append("виды: есть неиспользуемые виды без потребности камеры")
    return issues


def _save(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def build_jobs(frames: list[Any], master: str, model: tuple[str | None, str | None]) -> list[dict[str, Any]]:
    from app.services.plan_cinema import nodes as n
    from app.services.plan_cinema.shot_camera import camera_plan_from_attrs

    grouped: dict[str, dict[str, Any]] = {}
    for frame in frames:
        scene = n._scene_dict(frame)
        attrs = frame.attrs or {}
        passport = attrs.get("паспорт_локации")
        if not isinstance(passport, dict) or not str(passport.get("id") or "").strip():
            raise RuntimeError(f"Фоны: у сцены {scene['номер']} нет паспорта локации")
        shots = n._frames_of(frame)
        ids = [str(shot.get("id") or "") for shot in shots]
        if not ids or any(not sid for sid in ids) or len(ids) != len(set(ids)):
            raise RuntimeError(f"Фоны: у сцены {scene['номер']} пустые или повторяющиеся shot_id")
        camera = camera_plan_from_attrs(attrs)
        rows = camera["шоты"]
        location = str(passport["id"])
        job = grouped.setdefault(location, {"location_id": location, "passport": copy.deepcopy(passport), "scenes": [], "shots": []})
        if job["passport"] != passport:
            raise RuntimeError(f"Фоны: разные паспорта одного location_id {location}")
        by_id = {row["shot_id"]: row for row in rows}
        scene_shots = []
        for shot in shots:
            sid = str(shot["id"])
            item = {"shot_id": sid, "сцена": scene["номер"], "действие": shot.get("действие", ""),
                    "предметы_и_положения": shot.get("кто_где", ""),
                    "позы": shot.get("позы", ""), "предметы": copy.deepcopy(shot.get("предметы", [])),
                    "исходный_фон": shot.get("фон", ""), "место": shot.get("место", ""),
                    "камера": copy.deepcopy(by_id[sid])}
            job["shots"].append(item)
            scene_shots.append(sid)
        job["scenes"].append({"id": scene["id"], "номер": scene["номер"], "место": scene.get("место", ""),
                              "сцена": scene.get("сцена", ""), "shot_ids": scene_shots, "camera_source_key": camera.get("source_key"),
                              "previous_background_code": str(attrs.get("фон") or (attrs.get("постановка_фонов") or {}).get("фон") or "")})
    for job in grouped.values():
        prompt = n._render(master, ЛОКАЦИЯ=n._json(job["passport"]), СЦЕНЫ=n._json(job["scenes"]), ШОТЫ=n._json(job["shots"]))
        key = hashlib.sha256(n._json({"version": 2, "location": job["location_id"], "passport": job["passport"],
                                     "scenes": job["scenes"], "shots": job["shots"], "prompt": prompt, "model": model}).encode()).hexdigest()
        job.update(prompt=prompt, source_key=key)
    return list(grouped.values())


async def run_backgrounds(
    session: Any, project: Any, *, node_key: str, master: str, scene_numbers: list[int] | None = None,
) -> Any:
    from app.services.plan_cinema import nodes as n
    from app.services.plan_cinema.scene_scope import select_scenes
    from app.services.shot_stream_context import shot_stream

    apply = n._apply()
    frames = select_scenes(await apply.load_scenes(session, project), scene_numbers)
    if not frames:
        raise RuntimeError("Фоны: нет активных сцен")
    jobs = build_jobs(frames, master, n.node_llm_choice(project, node_key))
    answers: list[dict[str, Any]] = []
    root = Path(project.data_dir) / "backgrounds-received"

    async def worker(job: dict[str, Any]) -> dict[str, Any]:
        stem = re.sub(r"[^a-zA-Z0-9_-]", "_", job["location_id"])
        path = root / f"{stem}-{job['source_key']}.json"
        if path.is_file():
            cache = json.loads(path.read_text(encoding="utf-8"))
            payload = cache.get("result")
            if cache.get("source_key") != job["source_key"]:
                raise RuntimeError("Фоны: source_key checkpoint не совпадает")
        else:
            directory = path.with_suffix("")
            _save(directory / "request.json", {"source_key": job["source_key"], "prompt": job["prompt"]})
            with shot_stream(directory):
                text = await n._ask_text(project, node_key, job["prompt"], "Одна локация: все виды и покрытие без изменения камеры.")
            source = text.strip()
            if source.startswith("```"):
                lines = source.splitlines()
                source = "\n".join(lines[1:-1]) if lines[-1].strip() == "```" else source
            payload = json.loads(source)
        problems = schema_problems(payload, job["shots"])
        if problems:
            raise RuntimeError(f"Фоны {job['location_id']}: {'; '.join(problems[:6])}")
        _save(path, {"source_key": job["source_key"], "result": payload})
        return {**job, "result": payload}

    async def collect(answer: dict[str, Any]) -> None:
        answers.append(answer)

    await n._run_in_batches(jobs, worker, collect, size=4, stagger=0, rolling=True,
                            commit_as_completed=True, project_id=project.id, node_key=node_key,
                            label=lambda job: job["location_id"])
    # Preflight the catalog before live writes: partial publication must retain
    # old location rows used to verify the accepted reference image/passport.
    previous_locations: list[dict[str, Any]] = []
    if scene_numbers is not None:
        from app.services.plan_cinema.apply import artifact_path

        catalog_path = artifact_path(project, node_key, "backgrounds-v2.json")
        if catalog_path.exists():
            catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
            if not isinstance(catalog, dict) or not isinstance(catalog.get("локации"), list):
                raise ValueError("Фоны: повреждён каталог исходных референсов")
            previous_locations = catalog["локации"]
            codes = [row.get("фон") if isinstance(row, dict) else None for row in previous_locations]
            if any(not isinstance(code, str) or not code for code in codes) or len(set(codes)) != len(codes):
                raise ValueError("Фоны: неоднозначные коды каталога исходных референсов")
    # All locations must be received and structurally valid before any live writes.
    try:
        committed, archived = await _publish(session, project, jobs, answers, apply, partial=scene_numbers is not None)
        fresh_codes = {row["фон"] for row in committed}
        locations = [row for row in previous_locations if row["фон"] not in fresh_codes] + committed
        artifact = apply.save_artifact(project, node_key, "backgrounds-v2.json", {"version": 2, "локации": locations,
            "изображения": "не генерировались; старые PNG сохранены и не назначены новым кодам", "архивировано_старых_карточек": archived})
        await session.commit()
    except BaseException:
        await session.rollback()
        raise
    return n.NodeResult(reply_text=f"Фоны: локаций {len(committed)}, видов {sum(len(a['result']['виды']) for a in committed)}, "
                        f"шотов {sum(len(a['result']['покрытие']) for a in committed)}, PNG не генерировались", output_paths=[artifact])


async def _publish(
    session: Any, project: Any, jobs: list[dict], answers: list[dict], apply: Any, *, partial: bool = False,
) -> tuple[list[dict], int]:
    """Partial runs always allocate fresh codes and never archive shared entities."""
    entities = list((await session.execute(select(Entity).where(Entity.project_id == project.id, Entity.type == "background"))).scalars())
    existing_codes = {str(entity.code) for entity in entities}
    by_location = {str((entity.attrs or {}).get("location_id")): entity for entity in entities
                   if (entity.attrs or {}).get("background_plan_version") == 2 and not (entity.attrs or {}).get("archived")}
    reference_by_location: dict[str, str] = {}
    reference_attrs_by_location: dict[str, dict[str, Any]] = {}
    if partial:
        by_code = {str(entity.code): entity for entity in entities}
        for answer in answers:
            roots = set()
            for scene in answer["scenes"]:
                previous_code = scene.get("previous_background_code")
                previous = by_code.get(previous_code)
                if previous is None:
                    continue
                previous_attrs = previous.attrs or {}
                if str(previous_attrs.get("location_id") or "") != answer["location_id"]:
                    raise ValueError("Фоны: прежний фон выбранной сцены относится к другой локации")
                root = str(previous_attrs.get("location_reference_code") or previous_code)
                if not re.fullmatch(r"f\d+", root) or root not in by_code:
                    raise ValueError("Фоны: исходный референс выбранной сцены отсутствует")
                roots.add(root)
                inherited = previous_attrs.get("location_reference_attrs")
                snapshot = copy.deepcopy(inherited if isinstance(inherited, dict) else previous_attrs)
                snapshot.update(id=root, location_code=root)
                prior_snapshot = reference_attrs_by_location.get(answer["location_id"])
                if prior_snapshot is not None and prior_snapshot != snapshot:
                    raise ValueError("Фоны: у выбранных сцен разные снимки исходного референса")
                reference_attrs_by_location[answer["location_id"]] = snapshot
            if len(roots) > 1:
                raise ValueError("Фоны: у выбранных сцен разные исходные референсы локации")
            if roots:
                reference_by_location[answer["location_id"]] = roots.pop()
    next_code = max([int(code[1:]) for code in existing_codes if re.fullmatch(r"f\d+", code)] or [0]) + 1
    committed = []
    keep = set()
    order = {job["location_id"]: index for index, job in enumerate(jobs)}
    for answer in sorted(answers, key=lambda a: order[a["location_id"]]):
        entity = None if partial else by_location.get(answer["location_id"])
        code = str(entity.code) if entity is not None else f"f{next_code:02d}"
        if entity is None:
            next_code += 1
        keep.add(code)
        result = answer["result"]
        place = answer["scenes"][0]["место"] or answer["location_id"]
        await apply.write_entities(session, project, backgrounds=[{"id": code, "место": place, **result["локация"]}])
        entity = (await session.execute(select(Entity).where(Entity.project_id == project.id, Entity.type == "background", Entity.code == code))).scalar_one()
        attrs = dict(entity.attrs or {})
        attrs.update(background_plan_version=2, location_id=answer["location_id"], source_key=answer["source_key"],
                     camera_source_keys=[scene["camera_source_key"] for scene in answer["scenes"]],
                     виды=copy.deepcopy(result["виды"]), покрытие=copy.deepcopy(result["покрытие"]),
                     archived=False, inactive=False, image_status="not_generated", render_contract="views_2x2")
        reference = reference_by_location.get(answer["location_id"])
        if reference:
            attrs["location_reference_code"] = reference
            attrs["location_reference_attrs"] = copy.deepcopy(reference_attrs_by_location[answer["location_id"]])
        entity.attrs = attrs
        by_shot = {binding["shot_id"]: binding for binding in result["покрытие"]}
        for scene in answer["scenes"]:
            value = {"version": 2, "source_key": answer["source_key"], "location_id": answer["location_id"], "фон": code,
                     "camera_source_key": scene["camera_source_key"],
                     "шоты": [copy.deepcopy(by_shot[sid]) for sid in scene["shot_ids"]]}
            if reference:
                value["location_reference_code"] = reference
                value["location_reference_attrs"] = copy.deepcopy(reference_attrs_by_location[answer["location_id"]])
            await apply.write_scene_attrs(session, project, scene["id"], {"фон": code, "постановка_фонов": value})
        committed.append({"фон": code, "location_id": answer["location_id"], "source_key": answer["source_key"],
                          "паспорт": answer["passport"], "сцены": answer["scenes"], "result": result})
    archived = 0
    for entity in entities:
        if not partial and entity.code not in keep and not (entity.attrs or {}).get("archived"):
            entity.attrs = {**(entity.attrs or {}), "archived": True, "inactive": True}
            archived += 1
    return committed, archived
