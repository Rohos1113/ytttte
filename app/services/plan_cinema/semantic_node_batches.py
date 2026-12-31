"""Schema-specific adaptive units for the plan-cinema entry nodes.

Only rejected complete records are split. Accepted results are durable before the
next call; prompts are always rendered again from the selected semantic records.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from loguru import logger

from app.services.adaptive_batching import adaptive_ordered_batches, is_control_exception
from app.services.node_progress import accept_root, begin_roots, progress_root


def _nodes():
    from app.services.plan_cinema import nodes

    return nodes


def _folder(project: Any, node_key: str, kind: str) -> Path | None:
    directory = getattr(project, "data_dir", None)
    return Path(directory) / "excel_gpt_uploads" / node_key / "semantic" / kind if directory else None


def _identity(project: Any, node_key: str, master: str, **context: Any) -> dict[str, Any]:
    return {"version": 1, "prompt": master,
            "model": _nodes().node_llm_choice(project, node_key), **context}


def _check(issues: Any, label: str) -> None:
    if issues:
        raise ValueError(label + ": " + json.dumps(issues, ensure_ascii=False))


async def scene_replies(project: Any, node_key: str, master: str, text: str) -> list[Any]:
    """A whole sentence is the smallest source unit, including its whitespace."""
    from app.services.plan_cinema.scene_chunks import _sentence_ends

    n = _nodes()
    ends = _sentence_ends(text)
    starts = [0, *ends[:-1]]
    units = [text[start:end] for start, end in zip(starts, ends, strict=True)]
    split = n._split()

    async def call(part: list[str], prior: list[Any]) -> Any:
        from loguru import logger

        chunk = "".join(part)
        base_accompanying = (
            "Только этот фрагмент сценария. Целые предложения, без квоты пунктов. "
            "Локальные P1…Pn и номера сцен с 1; код объединит ответы. "
            "Все поля карточки обязательны. Не повторяй прошлые события."
        )
        if prior:
            previous = next(
                (reply[1][-1] for reply in reversed(prior) if reply[1]), None
            )
            if previous is not None:
                base_accompanying += "\nКонтекст стыка (не повторять): " + n._json(
                    {key: previous.get(key) for key in ("место", "персонажи", "примечание")}
                )
        prompt = n._render(master, ПЛАН=chunk)
        last_empty = False
        for attempt in range(1, 4):
            accompanying = base_accompanying
            if last_empty:
                accompanying += (
                    "\nПРЕДЫДУЩИЙ ОТВЕТ ПУСТОЙ: нет пунктов и нет заполненных сцен. "
                    "Верни полный JSON по этому фрагменту: пункты и сцены с непустыми "
                    "полями сцена, персонажи, событие, место."
                )
            raw = await n._ask_text(project, node_key, prompt, accompanying)
            points, scenes = split.parse_plan_reply(raw)
            points = [(code, split.fix_homoglyphs(value)) for code, value in points]
            scenes = [split.fix_scene_homoglyphs(scene) for scene in scenes]
            has_content = bool(points) and any(
                str(scene.get("сцена") or "").strip()
                or str(scene.get("событие") or "").strip()
                or scene.get("персонажи")
                for scene in scenes
            )
            if has_content:
                return points, scenes
            last_empty = True
            logger.warning(
                "[#%s] %s: пустой ответ сцен, попытка %s/3",
                getattr(project, "id", "?"), node_key, attempt,
            )
        raise ValueError("Пустой ответ сцен: нет пунктов и нет заполненных сцен")

    begin_roots(1)
    with progress_root("0"):
        return await adaptive_ordered_batches(
            units, call=call, checkpoint_dir=_folder(project, node_key, "scenes"),
            identity=_identity(project, node_key, master, text=text),
        )


def _scene_rows(payload: Any, part: list[dict[str, Any]], key: str = "сцены") -> list[dict[str, Any]]:
    rows = payload.get(key) if isinstance(payload, dict) else None
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError(f"Нужен список объектов {key}")
    expected = [row["номер"] for row in part]
    if [row.get("номер") for row in rows] != expected:
        raise ValueError("Нужны все исходные номера сцен ровно один раз в исходном порядке")
    return rows


def merge_cast(prior: list[Any], payload: dict[str, Any]) -> dict[str, Any]:
    """Freeze first accepted identity/ID; remap local collisions and variations."""
    from app.services.plan_cinema.gates import _fold, cast_duplicate_problems

    cards: list[dict[str, Any]] = []
    roles: list[dict[str, Any]] = []
    by_identity: dict[tuple[str, str], dict[str, Any]] = {}
    for reply in [*prior, payload]:
        local = reply.get("персонажи")
        if not isinstance(local, list) or not local:
            raise ValueError("Ответ без списка персонажи")
        _check(cast_duplicate_problems(local), "R-CAST-DUP")
        local_ids: dict[str, str] = {}
        local_names: dict[str, str] = {}
        if any(not isinstance(card, dict) for card in local):
            raise ValueError("Карточка персонажа должна быть объектом")
        ids = [card.get("id") for card in local]
        if any(not isinstance(code, str) or not re.fullmatch(r"c\d{2,}", code) for code in ids) or len(ids) != len(set(ids)):
            raise ValueError("Нужны уникальные id персонажей cNN")
        for source in local:
            card = copy.deepcopy(source)
            old = card["id"]
            name = str(card.get("имя") or "").strip()
            base = str(card.get("правила") or "").strip()
            if base:
                if base not in local_ids:
                    # A variant can refer to a previously accepted global base.
                    if not any(row["id"] == base for row in cards):
                        raise ValueError("Вариация ссылается на неизвестную основу " + base)
                    mapped_base = base
                else:
                    mapped_base = local_ids[base]
                name = re.sub(r"\(вариация c\d+\)", f"(вариация {mapped_base})", name)
                card["правила"] = mapped_base
            else:
                mapped_base = ""
            identity = (_fold(name.split(",")[0]), mapped_base)
            if not identity[0]:
                raise ValueError("Пустое имя персонажа")
            existing = by_identity.get(identity)
            if existing is None:
                card["id"] = f"c{len(cards) + 1:02d}"
                card["имя"] = name
                by_identity[identity] = card
                cards.append(card)
                existing = card
            local_ids[old] = existing["id"]
            local_names[str(source.get("имя"))] = existing["имя"]
        for source in reply.get("сцены") or []:
            row = copy.deepcopy(source)
            if not isinstance(row.get("персонажи"), list):
                raise ValueError("Сцена cast требует список персонажи")
            names = []
            for value in row["персонажи"]:
                if value in local_names:
                    value = local_names[value]
                elif value in local_ids:
                    value = next(card["имя"] for card in cards if card["id"] == local_ids[value])
                elif not any(value == card["имя"] for card in cards):
                    raise ValueError("В сцене неизвестный персонаж " + str(value))
                if value not in names:
                    names.append(value)
            row["персонажи"] = names
            roles.append(row)
    _check(cast_duplicate_problems(cards), "R-CAST-DUP merge")
    return {"персонажи": cards, "сцены": roles}


def _plan_for(data: dict[str, Any], part: list[dict[str, Any]]) -> str:
    refs = {ref for row in part for ref in row.get("id_плана") or []}
    points = data.get("пункты") or []
    if points:
        return "\n".join(f"{row['код']}: {row['текст']}" for row in points if row.get("код") in refs)
    return str(data.get("план_с_номерами") or "")


async def cast_payload(project: Any, node_key: str, master: str, data: dict[str, Any]) -> dict[str, Any]:
    n = _nodes()
    units = data.get("сцены") or []

    async def call(part: list[dict[str, Any]], prior: list[Any]) -> Any:
        accepted = merge_cast(prior[:-1], prior[-1]) if prior else {"персонажи": [], "сцены": []}
        prompt = n._render(master, ПЛАН_С_НОМЕРАМИ=_plan_for(data, part), СЦЕНЫ=n._json(part))
        payload = await n._ask_json(project, node_key, prompt,
            "Только исходные сцены этой пачки, сохрани номера. Принятый реестр, "
            "сохраняй имена и id известных людей: " + n._json(accepted["персонажи"]))
        _scene_rows(payload, part)
        merge_cast(prior, payload)  # Cross-batch duplicates/links fail inside adaptive call.
        return payload

    begin_roots(1)
    with progress_root("0"):
        replies = await adaptive_ordered_batches(
            units, call=call, checkpoint_dir=_folder(project, node_key, "cast"),
            identity=_identity(project, node_key, master, plan=data.get("пункты"), text=data.get("план_с_номерами")),
        )
    return merge_cast(replies[:-1], replies[-1])


async def cast_payload_full(project: Any, node_key: str, master: str, data: dict[str, Any]) -> dict[str, Any]:
    """Один вызов Cast на весь выход «Сцен по плану» без дробления.

    В промт уходят все сцены из ``plan_scenes.json`` (массив ``сцены``) и
    весь ``план_с_номерами``. Дробление по пачкам не применяется.
    """
    n = _nodes()
    scenes = data.get("сцены") or []
    prompt = n._render(
        master,
        ПЛАН_С_НОМЕРАМИ=str(data.get("план_с_номерами") or ""),
        СЦЕНЫ=n._json(data.get("сцены") or []),
    )
    payload = await n._ask_json(
        project,
        node_key,
        prompt,
        "Весь выход «Сцен по плану» целиком: все сцены, пункты и план. "
        "Верни реестр персонажей и привязку ко всем сценам входа.",
    )
    _scene_rows(payload, scenes)
    return merge_cast([], payload)


async def skeleton_scenes(project: Any, node_key: str, master: str, data: dict[str, Any], registry: Any) -> list[dict[str, Any]]:
    n = _nodes()

    async def call(part: list[dict[str, Any]], prior: list[Any]) -> Any:
        payload = await n._ask_json(project, node_key,
            n._render(master, СЦЕНЫ=n._json(part), РЕЕСТР=n._json(registry)),
            "Только эти сцены каркаса. Сохрани исходные номера; одна сцена входа = одна сцена ответа.")
        rows = _scene_rows(payload, part)
        for row in rows:
            if not isinstance(row.get("сцена"), str) or not row["сцена"].strip():
                raise ValueError("Каркас: пустое действие сцены")
            n._scene_attrs(row, list(row.get("id_плана") or []))
        return rows

    begin_roots(1)
    with progress_root("0"):
        replies = await adaptive_ordered_batches(
            data.get("сцены") or [], call=call, checkpoint_dir=_folder(project, node_key, "skeleton"),
            identity=_identity(project, node_key, master, registry=registry),
        )
    return [row for reply in replies for row in reply]


def _place_head(scene: dict[str, Any]) -> str:
    """Первый отрезок «место» до запятой — детерминированный ключ места."""
    place = str(scene.get("место") or "").strip().lower()
    return re.sub(r"\s+", " ", place.split(",", 1)[0].strip())


def _merge_same_place(plan: Any, scenes: list[dict[str, Any]]) -> Any:
    """Один паспорт на физическое место, даже если модель раздробила ID.

    Страховка повторяет детерминированное объединение из карты локаций. После
    неё план всё равно проверяется ``plan_problems``; сомнительный результат
    уходит в штатный путь с картой и паспортами.
    """
    if not isinstance(plan, dict):
        return plan
    locations = plan.get("locations")
    bindings = plan.get("scenes")
    if not isinstance(locations, dict) or not isinstance(bindings, dict):
        return plan
    by_place: dict[str, str] = {}
    for scene in scenes:
        number = str(scene.get("номер") or "")
        binding = bindings.get(number)
        if not isinstance(binding, dict):
            continue
        location_id = str(binding.get("location_id") or "")
        if not location_id:
            continue
        head = _place_head(scene)
        if not head:
            continue
        if head in by_place:
            binding["location_id"] = by_place[head]
        else:
            by_place[head] = location_id
    used = {
        str(binding.get("location_id") or "")
        for binding in bindings.values()
        if isinstance(binding, dict)
    }
    plan["locations"] = {
        key: value for key, value in locations.items() if str(key) in used
    }
    return plan


async def location_plan(path: Path, scenes: list[dict[str, Any]], registry: Any, ask: Any, *, master: str, project: Any, node_key: str) -> dict[str, Any]:
    """Один вызов на все локации; карта и паспорта — только fallback при отказе."""
    from app.services.plan_cinema.spatial_batch_planning import _key, _mapping_errors
    from app.services.plan_cinema.spatial_planning import plan_problems, render_location_prompt
    from app.services.video_style_prompts import append_video_style_prompts

    # Keep the established source key for downstream load_spatial_plan readers;
    # this adapter additionally freezes the prompt/model selection.
    begin_roots(2)
    source_key = _key({"version": 1, "scenes": scenes, "registry": list(registry)})
    adapter_key = _key(_identity(project, node_key, master))
    if path.is_file():
        saved = json.loads(path.read_text(encoding="utf-8"))
        if saved.get("source_key") == source_key and saved.get("adapter_key") == adapter_key:
            _check(plan_problems(saved.get("plan"), scenes), "Сохранённые локации")
            accept_root("maps")
            accept_root("passports")
            return saved["plan"]

    async def passport_request(
        selected: list[dict[str, Any]], fixed: dict[str, str] | None
    ) -> dict[str, Any]:
        prompt = render_location_prompt(master, selected, registry)
        if fixed is not None:
            prompt += "\nФиксированная карта паспортных ID (ровно один паспорт на ID): " + json.dumps(
                fixed, ensure_ascii=False)
        reply = await ask(prompt)
        _check(plan_problems(reply, selected), "Паспорта")
        if fixed is not None:
            if set(reply["locations"]) != set(fixed.values()):
                raise ValueError("Ответ должен сохранять точные паспортные ID")
            for scene in selected:
                if reply["scenes"][str(scene["номер"])]["location_id"] != fixed[str(scene["номер"])]:
                    raise ValueError("Привязка сцены поменяла паспортный ID")
        return reply

    # Обычный путь: одна модель сама выбирает локации и пишет паспорта.
    # Отказ, невалидный JSON или неполный ответ включают прежний устойчивый
    # путь с отдельной картой и батчами по локациям.
    try:
        reply = await passport_request(scenes, None)
        plan = _merge_same_place(reply, scenes)
        _check(plan_problems(plan, scenes), "Паспорта")
        _check(_mapping_errors(
            {"scenes": {
                str(number): binding["location_id"]
                for number, binding in plan["scenes"].items()
            }},
            {str(scene["номер"]) for scene in scenes},
        ), "Карта локаций")
    except Exception as exc:
        if is_control_exception(exc):
            raise
        logger.warning(
            "[#{}] {}: локации одним вызовом не приняты ({}); "
            "переход к карте и паспортам",
            getattr(project, "id", "?"), node_key, str(exc)[:300],
        )
    else:
        _save(path, {"source_key": source_key, "adapter_key": adapter_key, "plan": plan})
        accept_root("maps")
        accept_root("passports")
        return plan

    mapping_master = (Path(__file__).resolve().parents[3] / "templates" / "node_groups" / "plan_cinema" / "locations_map_ru.md").read_text(encoding="utf-8")
    # Карта — такой же семантический запрос ноды «Локации»: выбранный
    # стиль обязан быть в каждом её текстовом вызове, а не только в паспортах.
    mapping_master = append_video_style_prompts(project, mapping_master, "locations")

    async def map_call(part: list[dict[str, Any]], prior: list[Any]) -> Any:
        prompt = render_location_prompt(mapping_master, [{"номер": row["номер"], "место": row.get("место", "")} for row in part])
        prompt += "\nСохраняй принятые location_id для того же физического места: " + json.dumps(prior, ensure_ascii=False)
        reply = await ask(prompt)
        _check(_mapping_errors(reply, {str(row["номер"]) for row in part}), "Карта локаций")
        return reply

    identity = _identity(project, node_key, master, registry=registry, mapping_prompt=mapping_master)
    with progress_root("maps"):
        maps = await adaptive_ordered_batches(scenes, call=map_call,
            checkpoint_dir=_folder(project, node_key, "location-map"), identity=identity)
    mapping = {key: value for reply in maps for key, value in reply["scenes"].items()}
    # Детерминированная страховка поверх модели: если у сцен одинаковый
    # физический ключ (первый отрезок «место» до запятой), это одна локация,
    # даже если модель дала им разные location_id. Иначе «Фоны» получат две
    # карточки и две картинки на одно и то же место.
    by_place: dict[str, str] = {}
    for scene in scenes:
        number = str(scene["номер"])
        head = _place_head(scene)
        if not head:
            continue
        if head in by_place:
            mapping[number] = by_place[head]
        else:
            by_place[head] = mapping[number]
    groups: dict[str, list[dict[str, Any]]] = {}
    for scene in scenes:
        groups.setdefault(mapping[str(scene["номер"])], []).append(scene)
    units = [{"id": key, "scenes": group} for key, group in groups.items()]

    async def passport_call(part: list[dict[str, Any]], prior: list[Any]) -> Any:
        selected = [scene for unit in part for scene in unit["scenes"]]
        fixed = {str(scene["номер"]): unit["id"] for unit in part for scene in unit["scenes"]}
        return await passport_request(selected, fixed)

    with progress_root("passports"):
        replies = await adaptive_ordered_batches(units, call=passport_call,
            checkpoint_dir=_folder(project, node_key, "location-passports"), identity=identity)
    plan = {"locations": {}, "scenes": {}}
    for reply in replies:
        plan["locations"].update(reply["locations"])
        plan["scenes"].update(reply["scenes"])
    _check(plan_problems(plan, scenes), "Merge паспортов")
    _save(path, {"source_key": source_key, "adapter_key": adapter_key, "plan": plan})
    return plan


def _save(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


async def legacy_backgrounds(project: Any, node_key: str, master: str, built: dict[str, Any]) -> Any:
    n = _nodes()
    grouped: dict[str, list[Any]] = {}
    for scene in built["сцены"]:
        grouped.setdefault(built["keys"][scene["сцена"]], []).append(scene)
    units = [{"location": key, "scenes": rows} for key, rows in grouped.items()]

    async def call(part: list[Any], prior: list[Any]) -> Any:
        rows = [row for unit in part for row in unit["scenes"]]
        numbers = {row["сцена"] for row in rows}
        keys = {key: value for key, value in built["keys"].items() if key in numbers}
        frames = {key: value for key, value in built["frames"].items() if key in numbers}
        payload = await n._ask_json(project, node_key, n._render(master, КАДРЫ=n._json(rows)),
                                    "Только эти целые локации. Все сцены каждой локации вместе.")
        assigned = n._assign_backgrounds(payload.get("фоны"), scene_keys=keys, scene_frames=frames)
        _check(assigned["problems"], "Фоны")
        return assigned["cards"]

    begin_roots(1)
    with progress_root("0"):
        replies = await adaptive_ordered_batches(units, call=call,
            checkpoint_dir=_folder(project, node_key, "backgrounds"), identity=_identity(project, node_key, master))
    cards: list[dict[str, Any]] = []
    for reply in replies:
        for card in reply:
            cards.append({**card, "id": f"f{len(cards) + 1:02d}"})
    assigned = n._assign_backgrounds(cards, scene_keys=built["keys"], scene_frames=built["frames"])
    _check(assigned["problems"], "Merge фонов")
    return assigned


async def backgrounds_v2(session: Any, project: Any, *, node_key: str, master: str, scene_numbers: Any) -> Any:
    """A location's linked camera coverage is one indivisible schema record."""
    from app.services.plan_cinema import background_planning as bg
    from app.services.plan_cinema.scene_scope import select_scenes

    n = _nodes()
    apply = n._apply()
    frames = select_scenes(await apply.load_scenes(session, project), scene_numbers)
    if not frames:
        raise RuntimeError("Фоны: нет активных сцен")
    jobs = bg.build_jobs(frames, master, n.node_llm_choice(project, node_key))

    async def call(part: list[Any], prior: list[Any]) -> Any:
        # The public v2 schema is one location, so batches contain whole location
        # jobs and recurse between them. A failed single job is terminal.
        if len(part) != 1:
            raise ValueError("backgrounds-v2: один объект ответа на целую локацию")
        job = part[0]
        stem = re.sub(r"[^a-zA-Z0-9_-]", "_", job["location_id"])
        cache_path = Path(project.data_dir) / "backgrounds-received" / f"{stem}-{job['source_key']}.json"
        if cache_path.is_file():
            saved = json.loads(cache_path.read_text(encoding="utf-8"))
            payload = saved.get("result") if saved.get("source_key") == job["source_key"] else None
        else:
            from app.services.shot_stream_context import shot_stream

            directory = cache_path.with_suffix("")
            _save(directory / "request.json", {"source_key": job["source_key"], "prompt": job["prompt"]})
            with shot_stream(directory):
                text = await n._ask_text(project, node_key, job["prompt"], "Одна целая локация: виды и покрытие, сохрани камеру.")
            source = text.strip()
            if source.startswith("```"):
                lines = source.splitlines()
                source = "\n".join(lines[1:-1]) if lines[-1].strip() == "```" else source
            payload = json.loads(source)
        _check(bg.schema_problems(payload, job["shots"]), "Фоны " + job["location_id"])
        _save(cache_path, {"source_key": job["source_key"], "result": payload})
        return {**job, "result": payload}

    begin_roots(1)
    with progress_root("0"):
        answers = await adaptive_ordered_batches(jobs, call=call,
            checkpoint_dir=_folder(project, node_key, "backgrounds-v2"), identity=_identity(project, node_key, master),
            initial_oversize=len(jobs) > 1)
    previous = []
    if scene_numbers is not None:
        from app.services.plan_cinema.apply import artifact_path

        path = artifact_path(project, node_key, "backgrounds-v2.json")
        if path.exists():
            catalog = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(catalog, dict) or not isinstance(catalog.get("локации"), list):
                raise ValueError("Фоны: повреждён каталог исходных референсов")
            previous = catalog["локации"]
            codes = [row.get("фон") if isinstance(row, dict) else None for row in previous]
            if any(not isinstance(code, str) or not code for code in codes) or len(set(codes)) != len(codes):
                raise ValueError("Фоны: неоднозначные коды каталога исходных референсов")
    try:
        committed, archived = await bg._publish(session, project, jobs, answers, apply, partial=scene_numbers is not None)
        committed_codes = {row["фон"] for row in committed}
        artifact = apply.save_artifact(project, node_key, "backgrounds-v2.json", {
            "version": 2, "локации": [row for row in previous if row["фон"] not in committed_codes] + committed,
            "изображения": "не генерировались; старые PNG сохранены и не назначены новым кодам",
            "архивировано_старых_карточек": archived})
        await session.commit()
    except BaseException:
        await session.rollback()
        raise
    return n.NodeResult(reply_text=f"Фоны: локаций {len(committed)}, видов {sum(len(a['result']['виды']) for a in committed)}, "
                        f"шотов {sum(len(a['result']['покрытие']) for a in committed)}, PNG не генерировались", output_paths=[artifact])
