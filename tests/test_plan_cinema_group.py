"""Группа plan_cinema: пользовательская JSON-спека и диспетчер нод pk_*.

Проверяем то, что отвечает за подключение группы без правок исходной механики:

* ``node_groups/plan_cinema.json`` проходит штатный валидатор и загружается
  как пользовательская группа (16 нод, цепочка рёбер, ``project_meta``);
* id, подписи и промт-варианты не пересекаются со ``script_frames_qc``;
* диспетчер ``app/services/plan_cinema/nodes.py`` узнаёт свои ноды, а чужие —
  нет; активация требует ``meta.source_mode == "plan"`` и запрещает смесь
  групп на одном канвасе;
* старые файлы механики не менялись (``_saved_*`` — только при синхронизации).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import node_groups
from app.services.plan_cinema import nodes

GROUP_PATH = Path(__file__).resolve().parents[1] / "node_groups" / "plan_cinema.json"

EXPECTED_KEYS = [
    "pk_scenes",
    "pk_cast",
    "pk_items",
    "pk_skeleton",
    "pk_dialogues",
    "pk_locations",
    "pk_logic",
    "pk_space",
    "pk_shots",
    "pk_audit",
    "pk_camera",
    "pk_backgrounds",
    "pk_check",
    "pk_qc",
    "pk_style",
    "pk_report",
    "pk_fix",
    "pk_prompts",
]

EXPECTED_IDS = [f"n_excel_gpt_{key}" for key in EXPECTED_KEYS]

EXPECTED_LABELS = {
    "pk_scenes": "Сцены по плану",
    "pk_cast": "Персонажи",
    "pk_items": "Предметы",
    "pk_skeleton": "Каркас",
    "pk_dialogues": "Диалоги",
    "pk_locations": "Локации",
    "pk_logic": "Логика",
    "pk_space": "Пространство",
    "pk_shots": "Шоты",
    "pk_audit": "Проверка Шотов",
    "pk_camera": "Камера",
    "pk_check": "Проверка",
    "pk_backgrounds": "Фоны",
    "pk_qc": "QC",
    "pk_fix": "Правки кадров",
    "pk_style": "Стиль",
    "pk_report": "Отчёт",
    "pk_prompts": "Промты картинок",
}

CODE_NODES = {"pk_scenes", "pk_backgrounds", "pk_style", "pk_report", "pk_audit"}


def _raw() -> dict:
    return json.loads(GROUP_PATH.read_text(encoding="utf-8"))


def _group():
    return node_groups._group_from_dict(_raw(), builtin=False)


# ── JSON-спека ──────────────────────────────────────────────────────────────


def test_group_file_exists():
    assert GROUP_PATH.is_file(), f"нет спеки группы: {GROUP_PATH}"


def test_payload_passes_validator():
    errors = node_groups.validate_group_payload(_raw())
    assert errors == []


def test_group_identity():
    group = _group()
    assert group.group_id == "plan_cinema"
    assert group.title == "Кино по плану"
    assert group.category == "planning"
    assert group.default_after_type == "plan"
    assert group.project_meta == {"source_mode": "plan"}
    assert group.exit_edge_kind == "after"


def test_thirteen_nodes_in_chain_order():
    group = _group()
    assert [node.local_key for node in group.nodes] == EXPECTED_KEYS
    assert [node.preferred_id for node in group.nodes] == EXPECTED_IDS
    assert len(group.nodes) == 18


def test_labels_match_contract():
    group = _group()
    assert {node.local_key: node.label for node in group.nodes} == EXPECTED_LABELS


def test_node_masking_by_output_mode():
    group = _group()
    by_key = {node.local_key: node for node in group.nodes}
    for key, node in by_key.items():
        config = node.operator_config or {}
        expected = "artifact" if key in CODE_NODES | {"pk_camera", "pk_prompts"} else "project_file"
        assert config.get("outputMode") == expected, key
        assert node.slot_overflow is True, key
        if key in {"pk_scenes", "pk_backgrounds", "pk_style", "pk_report", "pk_prompts", "pk_camera", "pk_audit"}:
            assert config.get("transport") == "code", key
        else:
            assert config.get("transport") == "api", key


def test_prompt_variants():
    group = _group()
    variants = {node.local_key: node.prompt_variant for node in group.nodes}
    assert variants == {
        "pk_scenes": "plan_to_scenes",
        "pk_cast": "plan_cast",
        "pk_items": "plan_items",
        "pk_skeleton": "scene_skeleton_plan",
        "pk_dialogues": "plan_dialogues",
        "pk_locations": "locations_passport_ru",
        "pk_logic": "scene_logic_ru",
        "pk_space": "space_frames_plan_ru",
        "pk_shots": "scenes_to_frames_plan_ru",
        "pk_audit": None,
        "pk_camera": "camera_plan_ru",
        "pk_check": "shots_check_plan_ru",
        "pk_backgrounds": "plan_backgrounds",
        "pk_qc": "shots_qc_plan_ru",
        "pk_fix": "shots_fix_plan_ru",
        "pk_style": "style_noir_watercolour_16_09",
        "pk_report": None,
        "pk_prompts": None,
    }


def test_internal_edges_are_chain():
    group = _group()
    expected = [
        (EXPECTED_KEYS[i], EXPECTED_KEYS[i + 1], "after") for i in range(len(EXPECTED_KEYS) - 1)
    ]
    assert list(group.internal_edges) == expected


def test_entry_and_exit():
    group = _group()
    assert group.entry_keys == ("pk_scenes",)
    assert group.exit_key == "pk_prompts"


def test_group_is_loaded_as_custom():
    groups = node_groups.all_groups()
    assert "plan_cinema" in groups
    assert "plan_cinema" not in node_groups.NODE_GROUPS, "группа должна жить в node_groups/*.json"
    loaded = groups["plan_cinema"]
    assert [node.local_key for node in loaded.nodes] == EXPECTED_KEYS


def test_node_ids_do_not_collide_with_script_frames_qc():
    old = node_groups.all_groups().get("script_frames_qc")
    assert old is not None
    old_ids = {node.preferred_id for node in old.nodes}
    assert not (old_ids & set(EXPECTED_IDS))
    old_keys = {node.local_key for node in old.nodes}
    assert not (old_keys & set(EXPECTED_KEYS))


def test_locations_insert_after_dialogues_preserves_existing_graph():
    from copy import deepcopy

    from app.services.project_graph import apply_graph_ops

    old_nodes = [
        {"id": "dialogues", "type": "excel_gpt", "data": {"config": {"promptSlots": {"main": "chosen"}}}},
        {"id": "shots", "type": "excel_gpt", "data": {"lastResult": "keep"}},
    ]
    old_edges = [{"id": "dialogues-shots", "source": "dialogues", "target": "shots", "data": {"kind": "after"}}]
    snapshot = deepcopy((old_nodes, old_edges))
    spec = next(n for n in _group().nodes if n.local_key == "pk_locations")
    new_nodes, new_edges, _ = apply_graph_ops(
        old_nodes,
        old_edges,
        [{"op": "add_node", "id": spec.preferred_id, "type": spec.node_type,
          "label": spec.label, "after": "dialogues",
          "data": {"config": {"promptSlots": {"main": spec.prompt_variant}}}}],
    )
    assert (old_nodes, old_edges) == snapshot
    assert new_nodes[:2] == old_nodes
    assert {(e["source"], e["target"]) for e in new_edges} == {
        ("dialogues", spec.preferred_id), (spec.preferred_id, "shots")
    }


# ── Диспетчер ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("node_id", EXPECTED_IDS)
def test_dispatcher_recognizes_own_nodes(node_id: str):
    assert nodes.is_plan_cinema_node(node_id) is True
    spec = nodes.plan_cinema_node_spec(node_id)
    assert spec is not None
    assert spec.node_id == node_id


@pytest.mark.parametrize("node_key", EXPECTED_KEYS)
def test_dispatcher_recognizes_local_keys(node_key: str):
    assert nodes.is_plan_cinema_node(node_key) is True


@pytest.mark.parametrize(
    "node_key",
    [
        "n_excel_gpt_fw_shots",
        "n_excel_gpt_fw_qc",
        "n_excel_gpt_fw_style",
        "n_excel_gpt_sfq3_plan",
        "n_excel_gpt_cinema_shot_list",
        "",
        "n_excel_gpt_pk_unknown",
    ],
)
def test_dispatcher_ignores_foreign_nodes(node_key: str):
    assert nodes.is_plan_cinema_node(node_key) is False
    assert nodes.plan_cinema_node_kind(node_key) == ""


def test_dispatcher_kinds_in_order():
    assert [spec.kind for spec in nodes.plan_cinema_node_specs()] == [
        "intake",
        "dialogues_lf",
        "cast_lf",
        "items_lf",
        "locations_lf",
        "space_lf",
        "shots_lf",
        "audit_lf",
        "logic_audit",
        "scenes",
        "cast",
        "items",
        "skeleton",
        "dialogues",
        "locations",
        "light",
        "logic",
        "space",
        "shots",
        "audit",
        "integrity",
        "repair",
        "camera",
        "backgrounds",
        "qc",
        "style",
        "report",
        "fix",
        "check",
        "prompts",
        "prompts_v2",
    ]


def test_style_and_report_do_not_use_model():
    specs = {spec.kind: spec for spec in nodes.plan_cinema_node_specs()}
    assert specs["style"].uses_model is False
    assert specs["report"].uses_model is False
    assert specs["audit"].uses_model is True
    assert specs["audit"].prompt_variant == "shots_audit_units_ru"
    assert specs["audit_lf"].uses_model is False
    assert specs["cast_lf"].uses_model is True
    assert specs["items_lf"].uses_model is True
    assert specs["scenes"].uses_model is True


def test_audit_routes_to_llm_qc():
    """«Проверка Шотов» проверяет кадры LLM-QC, а не кодовым shots_audit."""
    assert nodes._HANDLERS["audit"] is nodes._run_audit_llm
    assert nodes._HANDLERS["audit_lf"] is nodes._run_audit


def test_integrity_node_is_registered():
    """«Целостность сценария» — LLM-нода со своим prompt-вариантом."""
    spec = nodes.plan_cinema_node_spec("n_excel_gpt_pk_integrity")
    assert spec is not None
    assert spec.kind == "integrity"
    assert spec.label == "Целостность сценария"
    assert spec.prompt_variant == "scenario_integrity_ru"
    assert spec.uses_model is True
    assert nodes._HANDLERS["integrity"] is nodes._run_integrity


def test_repair_node_is_registered():
    """«Ремонт целостности» — отдельная LLM-нода для дополнений."""
    spec = nodes.plan_cinema_node_spec("n_excel_gpt_pk_repair")
    assert spec is not None
    assert spec.kind == "repair"
    assert spec.label == "Задания целостности"
    assert spec.prompt_variant == "scenario_integrity_repair_ru"
    assert spec.uses_model is True
    assert nodes._HANDLERS["repair"] is nodes._run_repair_integrity_apply


@pytest.mark.asyncio
async def test_repair_with_tech_section_goes_to_full_branch(monkeypatch):
    from app.services.plan_cinema import apply

    marker = {"техническая_сверка": {"счётчики": {}}}
    monkeypatch.setattr(apply, "read_artifact", lambda *args, **kwargs: marker)

    async def fake_full(project, *, node_key, integrity_report):
        assert integrity_report is marker
        return "new-branch"

    monkeypatch.setattr(
        nodes, "_run_repair_integrity_apply_full", fake_full
    )
    result = await nodes._run_repair_integrity_apply(
        None, SimpleNamespace(id=7), node_key="n_excel_gpt_pk_repair"
    )
    assert result == "new-branch"


def test_activation_requires_plan_mode():
    with pytest.raises(ValueError, match="source_mode"):
        nodes.assert_plan_cinema_activation({}, "n_excel_gpt_pk_scenes")
    with pytest.raises(ValueError, match="source_mode"):
        nodes.assert_plan_cinema_activation({"source_mode": "voiceover"}, "n_excel_gpt_pk_cast")
    nodes.assert_plan_cinema_activation({"source_mode": "plan"}, "n_excel_gpt_pk_scenes")


def test_mixed_groups_conflict():
    meta = {
        "source_mode": "plan",
        "canvas_graph": {"nodes": [{"id": "n_excel_gpt_pk_scenes"}, {"id": "n_excel_gpt_fw_shots"}]},
    }
    error = nodes.mixed_group_conflict_error(meta)
    assert error and "script_frames_qc" in error
    with pytest.raises(ValueError, match="одну схему"):
        nodes.assert_plan_cinema_activation(meta)
    assert nodes.mixed_group_conflict_error({"source_mode": "plan"}) is None
    sfq3_meta = {
        "source_mode": "plan",
        "canvas_graph": {"nodes": [{"id": "n_excel_gpt_pk_qc"}, {"id": "n_excel_gpt_sfq3_plan"}]},
    }
    assert nodes.mixed_group_conflict_error(sfq3_meta)


def test_activation_ignored_for_foreign_node():
    nodes.assert_plan_cinema_activation({}, "n_excel_gpt_fw_shots")


def test_source_mode_default_is_voiceover():
    assert nodes.source_mode({}) == "voiceover"
    assert nodes.source_mode({"source_mode": "plan"}) == "plan"
    assert nodes.source_mode(None) == "voiceover"


def test_handlers_registered_for_every_kind():
    kinds = {spec.kind for spec in nodes.plan_cinema_node_specs()}
    assert set(nodes._HANDLERS) == kinds


def test_artifact_names_are_unique():
    names = [
        nodes.ARTIFACT_SCENES, nodes.ARTIFACT_SHOTS, nodes.ARTIFACT_AUDIT,
        nodes.ARTIFACT_QC, nodes.ARTIFACT_STYLE,
    ]
    assert len(set(names)) == len(names)


# ── Стиль: файл из папки стилей или загруженный текст ──────────────────────


def test_style_looks_like_style():
    """Мастер-промт шага — не стиль: длинный текст с разделами «##»."""
    assert nodes._looks_like_style("cinematic realism, feature-film still. " * 3)
    assert not nodes._looks_like_style("# Мастер промт\n\n## Роль\n\nТы режиссёр." * 20)
    assert not nodes._looks_like_style("коротко")


def test_style_from_uploaded_prompt_text(tmp_path, monkeypatch):
    """Имя загруженного файла без файла стиля — берём текст слота."""
    from app.services import frame_style, prompt_library
    body = (
        "cinematic realism, feature-film still. Photographic realism, natural skin "
        "texture, motivated practical light, 35mm anamorphic look, fine film grain."
    )
    prompt_file = tmp_path / "my_style.txt.md"
    prompt_file.write_text(body, encoding="utf-8")
    monkeypatch.setattr(
        prompt_library, "prompt_path", lambda step, name: prompt_file
    )
    text = nodes._style_text_from_slot("n_excel_gpt_pk_style", "my_style.txt", body)
    assert text == body
    assert frame_style.normalize_style_text(text) == text


def test_style_from_slot_rejects_master_prompt(tmp_path, monkeypatch):
    """Если в слоте лежит мастер-промт шага, а не стиль — отдаём пусто."""
    from app.services import prompt_library

    master = "# Мастер промт\n\n## Роль\n\nТы раскадровщик.\n" * 40
    monkeypatch.setattr(prompt_library, "prompt_path", lambda step, name: tmp_path / "нет.md")
    assert nodes._style_text_from_slot("n_excel_gpt_pk_style", "default", master) == ""


def test_apply_style_to_kadry_styles_master_and_children(monkeypatch):
    """Стиль ложится на K1 и остальные кадры сцены через штатный keys-frame_style."""
    import sqlalchemy.orm.attributes as sa_attrs

    monkeypatch.setattr(sa_attrs, "flag_modified", lambda *a, **k: None)
    from app.services import frame_style

    scene = _FakeFrame(
        1,
        1,
        {
            "кадры": [
                {
                    "id": "1.1",
                    "роль": "K1",
                    "промт_картинки": "Сцена: ночной город, человек идёт.",
                },
                {
                    "id": "1.2",
                    "parent_id": None,
                    "промт_картинки": "Сцена: ночной город, человек стоит.",
                },
            ]
        },
    )
    counts = nodes._apply_style_to_kadry(
        frame_style, scene, "стиль: тёмный нуар, контражур, дождь", "style_test", 4200
    )
    assert counts["master"] == 1
    assert counts["children"] == 1
    kadry = scene.attrs["кадры"]
    assert "нуар" in (kadry[0].get("промт_картинки") or "")
    assert "нуар" in (kadry[1].get("промт_картинки") or "")
    assert kadry[1].get("стиль") == "style_test"
    assert kadry[1].get("промт_без_стиля")

# ── Архив прежнего разбиения не попадает в генерацию картинок ──────────────


class _FakeFrame:
    def __init__(self, frame_id: int, number: int, attrs: dict) -> None:
        self.id = frame_id
        self.number = number
        self.sort_key = float(number)
        self.attrs = attrs
        self.image_prompt = "старый промт"
        self.animation_prompt = "старый анимационный промт"
        self.status = "image_prompt_ready"


class _FakeSession:
    def __init__(self, frames: list[_FakeFrame]) -> None:
        self.frames = frames
        self.created: list[object] = []

    async def flush(self) -> None:  # noqa: D401 — совместимость с AsyncSession
        return None

    def add(self, obj: object) -> None:
        self.created.append(obj)

    async def execute(self, _statement):
        class _Result:
            def scalars(self):
                return self

            def first(self):
                return None

        return _Result()


class _FakeApply:
    def __init__(self, frames: list[_FakeFrame]) -> None:
        self.frames = frames

    async def load_scenes(self, session, project):
        return self.frames


def test_archived_scene_cells_leave_generation_queue(monkeypatch):
    """Смена числа сцен: старые ячейки уходят в архив и в генерацию не идут."""
    # keys: матрица активности кадра живёт в app.orchestrator.validators.activity_flags
    from app.orchestrator.validators.activity_flags import frame_is_active

    old = [_FakeFrame(11, 1, {"источник": "pk", "номер": 1})]
    session = _FakeSession(old)
    monkeypatch.setattr(nodes, "_apply", lambda: _FakeApply(old))

    new_scenes = [{"номер": 1}, {"номер": 2}]
    step1 = [{"номер": 1}, {"номер": 2}]
    import asyncio

    class _FakeProject:
        id = 82

    created = asyncio.run(
        nodes._ensure_scene_cells(session, _FakeProject(), new_scenes, step1)
    )
    assert created is not None

    archived = old[0]
    assert archived.attrs["источник"] == "pk_archived"
    assert archived.attrs["удалён"] is True
    assert archived.image_prompt == ""
    assert archived.animation_prompt == ""
    assert archived.number >= 100000
    # платная генерация обязана видеть архивный кадр как неактивный
    assert frame_is_active(archived.attrs) is False
    new_cells = [
        obj
        for obj in session.created
        if (getattr(obj, "attrs", None) or {}).get("источник") == "pk"
    ]
    assert len(new_cells) == 2


# ── Имена персонажей в сценах → коды реестра ───────────────────────────────


class _NameFrame:
    def __init__(self, frame_id: int, number: int, attrs: dict) -> None:
        self.id = frame_id
        self.number = number
        self.sort_key = float(number)
        self.uuid = f"uuid-{frame_id}"
        self.attrs = attrs


class _MapApply:
    """Фейк apply: реестр персонажей + сцены, запоминает записанные attrs."""

    def __init__(self, registry: dict[str, dict], frames: list[_NameFrame]) -> None:
        self.registry = registry
        self.frames = frames
        self.written: dict[str, dict] = {}

    async def load_characters(self, _session, _project):
        return self.registry

    async def load_scenes(self, _session, _project):
        return self.frames

    async def write_scene_attrs(self, _session, _project, scene_uuid, attrs):
        self.written[scene_uuid] = dict(attrs)
        for frame in self.frames:
            if frame.uuid == scene_uuid:
                frame.attrs = dict(attrs)


def test_mapping_scene_names_to_codes(monkeypatch):
    """Повторный прогон «Сцен» пишет имена — «Диалоги» сами пересобирают коды."""
    registry = {
        "c01": {"имя": "Аделфус, новобранец Имперской Гвардии"},
        "c05": {"имя": "Геннэдиус, новобранец четвёртой роты"},
    }
    frames = [
        _NameFrame(1, 1, {"источник": "pk", "персонажи": ["Аделфус", "Геннэдиус", "новобранцы"]}),
        _NameFrame(2, 2, {"источник": "pk", "персонажи": ["c01"]}),
    ]
    apply = _MapApply(registry, frames)
    monkeypatch.setattr(nodes, "_apply", lambda: apply)

    import asyncio

    class _FakeProject:
        id = 82

    mapped = asyncio.run(nodes._map_scene_characters_to_codes(object(), _FakeProject()))
    # Незнакомое имя кодом не становится: «новобранцы» выпадает.
    assert frames[0].attrs["персонажи"] == ["c01", "c05"]
    # Уже кодовые списки не переписываются, второй прогон идемпотентен.
    assert frames[1].attrs["персонажи"] == ["c01"]
    assert mapped == 2
    assert "uuid-2" not in apply.written


# ── Старая механика не тронута нашими файлами ──────────────────────────────


def test_package_does_not_shadow_old_modules():
    import app.services.plan_cinema.apply as plan_apply

    assert plan_apply.__name__ == "app.services.plan_cinema.apply"
    assert nodes.GROUP_ID == "plan_cinema"


