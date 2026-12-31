"""Reference snapshots used only by Montage's free prompt change action."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.services.llm_override import NodeLlmOverride


@dataclass(frozen=True)
class PromptChangeRefs:
    sources: tuple[Path, ...]
    digests: tuple[str, ...]
    files: list[Path]
    manifest: str

    def assert_current(self, sources: list[Path]) -> None:
        """Do not publish a rewrite after the operator changed its inputs."""
        current = tuple(Path(path) for path in sources)
        try:
            digests = tuple(hashlib.sha256(path.read_bytes()).hexdigest() for path in current)
        except OSError as exc:
            raise RuntimeError("Описание изменения: референсы изменились; повторите действие") from exc
        if current != self.sources or digests != self.digests:
            raise RuntimeError("Описание изменения: референсы изменились; повторите действие")


def freeze_prompt_change_refs(
    refs: list[Path], directory: Path, *, frame: Any = None,
    descriptions: list[str] | None = None,
) -> PromptChangeRefs:
    """Freeze the exact ordered generation attachments; never silently truncate."""
    if len(refs) > 8:
        raise RuntimeError(
            f"Описание изменения: {len(refs)} референсов, GPT принимает максимум 8; "
            "сократите набор референсов и повторите действие"
        )
    from app.services.montage_frame_refs import manual_refs, ref_name

    labels = {
        Path(str(row.get("file") or "")).name: ref_name(row)
        for row in manual_refs(frame)
    } if frame is not None else {}
    sources: list[Path] = []
    files: list[Path] = []
    digests: list[str] = []
    rows: list[dict[str, Any]] = []
    for index, source in enumerate(refs, 1):
        source = Path(source)
        if not source.is_file():
            raise RuntimeError(f"Описание изменения: отсутствует референс {source.name}")
        data = source.read_bytes()
        frozen = directory / f"{index:02d}" / source.name
        frozen.parent.mkdir(parents=True, exist_ok=True)
        frozen.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        code = re.search(r"(?<![a-z0-9])([cfpi]\d{2,})(?!\d)", source.stem, re.I)
        kind = next((kind for folder, kind in (
            ("characters", "character"), ("items", "item"),
            ("backgrounds", "background"), ("locations", "background"),
            ("scenes", "previous_frame"),
        ) if folder in source.parts), "reference")
        rows.append({
            "image_index": index, "attachment": frozen.name,
            "source_file": source.name, "code": code.group(1).lower() if code else "",
            "kind": kind, "name": labels.get(source.name) or source.stem,
            "description": next((
                re.sub(r"^Image\s+\d+", f"Image {index}", text.strip(), flags=re.I)
                for text in (descriptions or []) if isinstance(text, str) and (
                    (code is not None and re.search(rf"\b{re.escape(code.group(1))}\b", text, re.I))
                    or (kind == "background" and re.search(r"локаци|location|background", text, re.I))
                    or (kind == "previous_frame" and re.search(r"прошл|previous", text, re.I))
                )
            ), (descriptions[index - 1] if descriptions and len(descriptions) == len(refs)
                and source.name not in labels else f"Image {index} — {kind}: {labels.get(source.name) or source.stem}")),
        })
        sources.append(source)
        files.append(frozen)
        digests.append(digest)
    return PromptChangeRefs(
        tuple(sources), tuple(digests), files,
        json.dumps(rows, ensure_ascii=False, indent=2),
    )


async def resolve_legacy_change_inputs(
    session: Any, project: Any, frame: Any, *, shot: int,
) -> tuple[str, list[Path]]:
    """Montage selection, including manual refs and hidden ids, without slot truncation."""
    from sqlalchemy import select

    from app.models import Frame
    from app.orchestrator.steps.generate_images import (
        _background_ref_for_frame,
        _collect_ref_paths,
        _coverage_parent_png,
    )
    from app.services.montage_board import (
        _item_ids_from_attrs,
        _merge_ref_ids,
        _person_ids_from_attrs,
        _vo_parent_and_members,
    )
    from app.services.montage_board_regen import _lock_montage_image_refs, resolve_image_prompt
    from app.services.montage_frame_refs import append_manual_ref_note, hidden_ref_ids, manual_ref_paths
    from app.services.plan_cinema.image_prompt_refs_v2 import validate_reference_transport
    from app.services.plan_shot2 import find_shot1_image
    from app.services.vo_shot_expand import uses_parent_still

    frames = list((await session.execute(
        select(Frame).where(Frame.project_id == project.id).order_by(Frame.number)
    )).scalars().all())
    _parent, members = _vo_parent_and_members(frames, frame)
    hidden = {code.lower() for member in members for code in hidden_ref_ids(member)}
    refs = manual_ref_paths(project.data_dir, frame)
    child = False
    still = find_shot1_image(project.data_dir / "scenes", frame.number) if shot == 2 else None
    if still is None and uses_parent_still(frame):
        still = await _coverage_parent_png(session, project, frame)
        if still is None:
            raise RuntimeError("Описание изменения: нет still родителя; сначала сгенерируйте родителя")
    if still is not None:
        refs.append(still)
        child = True
    else:
        background = await _background_ref_for_frame(session, project, frame.number)
        if background is not None:
            refs.append(background)
        people = _merge_ref_ids(*[_person_ids_from_attrs(member.attrs) for member in members])
        items = _merge_ref_ids(*[_item_ids_from_attrs(member.attrs)[0] for member in members])
        for ids, kind, folder in ((people, "character", "characters"), (items, "item", "items")):
            ids = [code for code in ids if code.lower() not in hidden]
            refs.extend(await _collect_ref_paths(
                session, project, ids, kind=kind, base_dir=project.data_dir / folder,
                frame_number=frame.number, max_count=len(ids),
            ))
        product = ((project.meta or {}).get("permanent_product") or {}).get("reference_image_path")
        if product and Path(product).is_file():
            refs.append(Path(product))
    # Hidden codes are exact identifiers: c01 must not hide c010.
    refs = list(dict.fromkeys(path for path in refs if not any(
        re.search(rf"(?<![a-z0-9]){re.escape(code)}(?![a-z0-9])", path.stem, re.I)
        for code in hidden
    )))
    validate_reference_transport(project, refs)
    prompt = append_manual_ref_note(await resolve_image_prompt(session, project, frame, shot), frame)
    return _lock_montage_image_refs(project, frame, prompt, refs, child=child)


async def resolve_shot_change_inputs(
    session: Any, project: Any, card: dict[str, Any], *, is_end: bool,
) -> tuple[str, list[Path]]:
    from app.services.plan_cinema import shots_render

    if "image_prompt" in card:
        from app.services.plan_cinema.image_prompt_refs_v2 import resolve_card_refs

        resolved = await resolve_card_refs(
            session, project, card, phase="end" if is_end else "start",
        )
        return resolved.prompt, resolved.refs
    else:
        prompt = str(card.get("промт_картинки_конец" if is_end else "промт_картинки") or "").strip()
        if not prompt:
            raise RuntimeError("Описание изменения: у выбранного шота нет промта")
        refs = shots_render._ref_files(project, card)
    from sqlalchemy import select

    from app.models import Frame
    from app.services.montage_frame_refs import hidden_ref_ids, manual_ref_paths
    from app.services.plan_cinema.image_prompt_refs_v2 import validate_reference_transport

    frames = list((await session.execute(select(Frame).where(Frame.project_id == project.id))).scalars().all())
    owner = next((frame for frame in frames if any(
        isinstance(row, dict) and row.get("id") == card.get("id")
        for row in (getattr(frame, "attrs", None) or {}).get("кадры", [])
    )), None)
    hidden = hidden_ref_ids(owner) if owner is not None else []
    refs = [path for path in refs if not any(
        re.search(rf"(?<![a-z0-9]){re.escape(code)}(?![a-z0-9])", path.stem, re.I)
        for code in hidden
    )]
    if owner is not None:
        refs.extend(manual_ref_paths(project.data_dir, owner))
    refs = list(dict.fromkeys(refs))
    validate_reference_transport(project, refs)
    return prompt, refs


def apply_montage_reference_choices(
    project: Any, owner: Any, card: dict[str, Any], state: dict[str, Any],
    prompt: str, refs: list[Path],
) -> tuple[str, list[Path]]:
    """Derive montage attachments and matching suffix; canonical card stays unchanged."""
    from copy import deepcopy

    from app.services.montage_frame_refs import hidden_ref_ids, manual_ref_paths, manual_refs, ref_name
    from app.services.plan_cinema.prompt_blocks import prompt_body, prompt_suffix

    if owner is None:
        return prompt, refs
    hidden = hidden_ref_ids(owner)
    effective = [path for path in refs if not any(
        re.search(rf"(?<![a-z0-9]){re.escape(code)}(?![a-z0-9])", path.stem, re.I)
        for code in hidden
    )]
    effective = list(dict.fromkeys([*effective, *manual_ref_paths(project.data_dir, owner)]))
    if effective == refs:
        return prompt, refs
    original_lines = state.get("reference_descriptions") or []
    labels = {Path(str(row.get("file") or "")).name: ref_name(row) for row in manual_refs(owner)}
    descriptions = []
    for index, path in enumerate(effective, 1):
        if path in refs:
            old_index = refs.index(path) + 1
            line = next((text for text in original_lines if isinstance(text, str)
                         and re.match(rf"^Image\s+{old_index}\b", text.strip(), re.I)), "")
        else:
            line = ""
        descriptions.append(
            re.sub(r"^Image\s+\d+", f"Image {index}", line, flags=re.I) if line
            else f"Image {index} — reference: {labels.get(path.name) or path.stem}"
        )
    derived = deepcopy(state)
    body = prompt_body(prompt, state, card)
    if body is None:
        body = prompt
    derived["reference_descriptions"] = descriptions
    return f"{body}\n{prompt_suffix(derived, card)}".strip(), effective


def prompt_change_model(bound: NodeLlmOverride) -> NodeLlmOverride:
    """Choose GPT 6.1 on the bound provider; reject unsupported routes explicitly."""
    from dataclasses import replace

    provider = str(bound.provider or "").lower()
    if provider in {"52pay", "pay52"}:
        from app.services.pay52_routes import resolve_text

        model_id = "gpt-6.1-sol-pay52"
        route = resolve_text(model_id)
        if route is None or route.api_model != "gpt-6.1-sol":
            raise RuntimeError("Описание изменения: GPT 6.1 не настроен на текущем провайдере 52pay")
        provider = "52pay"
    elif provider == "vibecode":
        from app.settings import settings

        if not str(settings.vibecode_api_key or "").strip():
            raise RuntimeError("Описание изменения: GPT 6.1 не настроен на текущем провайдере vibecode")
        model_id = "gpt-6.1-sol-vibecode"
    else:
        raise RuntimeError(
            f"Описание изменения: GPT 6.1 недоступен на текущем провайдере {provider or 'не выбран'}"
        )
    return replace(bound, model_id=model_id, provider=provider, label="GPT 6.1 Sol")
