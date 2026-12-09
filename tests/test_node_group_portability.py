import copy
import hashlib
from types import SimpleNamespace

import pytest

from app.services import node_group_portability as portable
from app.services import prompt_library


def project(nodes, **meta):
    return SimpleNamespace(tenant_id=None, prompt_overrides={}, gpt_text_overrides={},
                           meta={"canvas_graph": {"nodes": nodes}, **meta})


def node(nid, typ):
    return {"id": nid, "type": typ, "data": {"config": {}}}


def payload(nodes):
    return {"group_id": "test", "nodes": [{"preferred_id": n["id"], "node_type": n["type"],
                                             "local_key": n["id"]} for n in nodes]}


def test_export_freezes_exact_selected_cache_prompt_and_omits_results(monkeypatch):
    n = node("n_music_2", "music")
    n["data"]["config"]["promptSlots"] = {"main": "selected"}
    p = project([n], source_mode="plan_cinema", user_stop=True,
                node_checks={"heroes": {"settings": {"agent": "default", "maxRetries": 0},
                                        "units": {"private": "generated"}, "job": {"running": True}}})
    text = "CALIBRATED exact\n{{BRIEF}}\n"
    monkeypatch.setattr(prompt_library, "resolve_project_prompt_with_source", lambda *a, **k: ("selected", "slot"))
    monkeypatch.setattr(prompt_library, "read_prompt", lambda *a, **k: text)
    raw = payload([n])
    before = copy.deepcopy(raw)
    before_meta = copy.deepcopy(p.meta)
    exported = portable.portable_group_payload(p, raw)
    asset = exported["nodes"][0]["prompt_assets"][0]
    assert asset == {"step": "music", "name": "selected", "text": text,
                     "sha256": hashlib.sha256(text.encode()).hexdigest()}
    monkeypatch.setattr(prompt_library, "read_prompt", lambda *a, **k: "CONFLICTING OTHER MACHINE")
    assert asset["text"] == text
    assert exported["nodes"][0]["node_config"]["promptSlots"]["main"] == "selected"
    assert exported["project_meta"] == {"source_mode": "plan_cinema", "node_checks": {
        "heroes": {"settings": {"agent": "default", "maxRetries": 0}}}}
    assert raw == before and p.meta == before_meta


def test_group_fallback_matches_runtime_disk_instead_of_conflicting_db(tmp_path, monkeypatch):
    nid = "n_excel_gpt_pk_cast"
    n = node(nid, "excel_gpt")
    text = "Raw group template {{ТЕМА}}\n"
    (tmp_path / "plan_cast.md").write_text(text, encoding="utf-8")
    monkeypatch.setattr(prompt_library, "node_group_prompts_dir", lambda *a: tmp_path)
    monkeypatch.setattr(prompt_library, "read_prompt", lambda *a, **k: (_ for _ in ()).throw(AssertionError("runtime fallback bypasses DB")))
    out = portable.portable_group_payload(project([n]), payload([n]))
    assert out["nodes"][0]["prompt_assets"][0]["text"] == text
    assert out["nodes"][0]["node_config"]["promptSlots"] == {"main": "plan_cast"}


def test_direct_and_deterministic_nodes_do_not_export_phantom_templates(monkeypatch):
    ns = [node("n_excel_gpt_pk_camera", "excel_gpt"), node("n_excel_gpt_pk_prompts_v2", "excel_gpt"),
          node("n_excel_gpt_pk_report", "excel_gpt"), node("n_images_2", "images"), node("n_audio_2", "audio")]
    monkeypatch.setattr(prompt_library, "read_prompt", lambda *a, **k: (_ for _ in ()).throw(AssertionError("code node reads no master")))
    out = portable.portable_group_payload(project(ns), payload(ns))
    assert all(n["prompt_assets"] == [] for n in out["nodes"])


def test_custom_text_takes_precedence_and_is_not_interpolated(monkeypatch):
    n = node("n_excel_gpt_pk_cast", "excel_gpt")
    p = project([n], custom_prompts={n["id"]: {"main": "meta text", "aux": "Exact {{THING}}"}})
    p.gpt_text_overrides = {n["id"]: "Winner {{ТЕМА}}\n"}
    monkeypatch.setattr(prompt_library, "read_prompt", lambda *a, **k: (_ for _ in ()).throw(AssertionError("custom wins")))
    out = portable.portable_group_payload(p, payload([n]))["nodes"][0]
    assert out["prompt_texts"] == {"main": "Winner {{ТЕМА}}\n", "aux": "Exact {{THING}}"}
    assert out["prompt_assets"] == [] and out["prompt_variant"] is None


def test_selected_group_file_fallback_is_preserved(tmp_path, monkeypatch):
    n = node("n_excel_gpt_pk_scenes", "excel_gpt")
    n["data"]["config"]["promptSlots"] = {"main": "selected_scene"}
    (tmp_path / "selected_scene.md").write_text("exact selected\n", encoding="utf-8")
    monkeypatch.setattr(prompt_library, "node_group_prompts_dir", lambda *a: tmp_path)
    monkeypatch.setattr(prompt_library, "read_prompt", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("not in general library")))
    out = portable.portable_group_payload(project([n]), payload([n]))["nodes"][0]
    assert out["prompt_assets"][0]["text"] == "exact selected\n"
    assert out["node_config"]["promptSlots"]["main"] == "selected_scene"


@pytest.mark.parametrize("explicit", [False, True])
def test_reexport_preserves_imported_assets_before_local_files(tmp_path, monkeypatch, explicit):
    n = node("n_excel_gpt_pk_logic", "excel_gpt")
    names = {"main": "scene_logic_ru", "logic_review": "scene_logic_review_ru"}
    if explicit:
        n["data"]["config"]["promptSlots"] = names.copy()
    assets = [portable._asset("excel_gpt", name, f"Frozen {name} {{TOPIC}}\n") for name in names.values()]
    p = project([n], node_prompt_assets={n["id"]: assets, "outside_group": []})
    before = copy.deepcopy(p.meta)
    monkeypatch.setattr(prompt_library, "node_group_prompts_dir", lambda *a: tmp_path)
    monkeypatch.setattr(prompt_library, "read_prompt", lambda *a, **k: (_ for _ in ()).throw(AssertionError("imported wins")))
    out = portable.portable_group_payload(p, payload([n]))
    assert out["nodes"][0]["prompt_assets"] == assets
    assert out["nodes"][0]["node_config"]["promptSlots"] == names
    assert "node_prompt_assets" not in out["project_meta"]
    assert p.meta == before


def test_auxiliary_slots_are_pinned_and_hero_style_is_read_once(tmp_path, monkeypatch):
    n = node("n_excel_gpt_pk_locations", "excel_gpt")
    for name in ("locations_passport_ru", "locations_map_ru"):
        (tmp_path / f"{name}.md").write_text(name, encoding="utf-8")
    monkeypatch.setattr(prompt_library, "node_group_prompts_dir", lambda *a: tmp_path)
    out = portable.portable_group_payload(project([n]), payload([n]))["nodes"][0]
    assert out["node_config"]["promptSlots"] == {"main": "locations_passport_ru", "locations_map": "locations_map_ru"}
    hero = node("n_hero_2", "hero")
    reads = []
    def resolve(_overrides, step, **kwargs):
        return ("appearance" if step == "hero_style" else "sheet"), "global"
    def read(step, name, **kwargs):
        reads.append((step, name))
        return f"Exact {name}"
    monkeypatch.setattr(prompt_library, "resolve_project_prompt_with_source", resolve)
    monkeypatch.setattr(prompt_library, "read_prompt", read)
    out = portable.portable_group_payload(project([hero]), payload([hero]))["nodes"][0]
    assert reads == [("hero", "sheet"), ("hero_style", "appearance")]
    assert out["node_config"]["promptSlots"] == {"main": "sheet", "style": "appearance"}


def test_legacy_runtime_contracts_and_location_results_are_excluded():
    n = node("n_images_2", "images")
    p = project([n], render_prompt_contract={"old": "topdown"}, background_style={"n_backgrounds": "legacy"},
                location_card_overrides={"room": {"prompt": "User calibrated prompt", "file": "private.png", "result": {}},
                                         "generated": {"file": "private.png"}})
    before = copy.deepcopy(p.meta)
    out = portable.portable_group_payload(p, payload([n]))
    assert out["project_meta"] == {"location_card_overrides": {"room": {"prompt": "User calibrated prompt"}}}
    assert p.meta == before
