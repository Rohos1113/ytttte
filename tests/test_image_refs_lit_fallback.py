from pathlib import Path

from app.services.plan_cinema import image_prompt_refs_v2 as refs
from app.services.plan_cinema import light_images


def _setup(monkeypatch, tmp_path):
    base = tmp_path / "backgrounds" / "temple_square.png"
    base.parent.mkdir(parents=True, exist_ok=True)
    base.write_bytes(b"base")
    monkeypatch.setattr(refs, "_direct_location_file", lambda project, location: base)
    return base


def test_location_reference_prefers_current_lit_location(monkeypatch, tmp_path):
    base = _setup(monkeypatch, tmp_path)
    lit = tmp_path / "light_nodes" / "locations" / "temple_square-lit.png"
    lit.parent.mkdir(parents=True, exist_ok=True)
    lit.write_bytes(b"lit")
    monkeypatch.setattr(
        light_images,
        "current_lit_locations",
        lambda project: ({"temple_square": lit}, frozenset({"temple_square"})),
    )

    got = refs._location_reference_file(
        None,
        {"location_id": "temple_square", "path": str(base)},
    )

    assert Path(got) == lit


def test_location_reference_falls_back_when_project_has_no_light_profiles(monkeypatch, tmp_path):
    base = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(
        light_images,
        "current_lit_locations",
        lambda project: ({}, frozenset()),
    )

    got = refs._location_reference_file(
        None,
        {"location_id": "temple_square", "path": str(base)},
    )

    assert Path(got) == base


def test_location_reference_falls_back_when_lit_file_for_location_is_absent(monkeypatch, tmp_path):
    base = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(
        light_images,
        "current_lit_locations",
        lambda project: ({}, frozenset({"temple_square"})),
    )

    got = refs._location_reference_file(
        None,
        {"location_id": "temple_square", "path": str(base)},
    )

    assert Path(got) == base


def test_location_reference_falls_back_when_light_data_is_unreadable(monkeypatch, tmp_path):
    base = _setup(monkeypatch, tmp_path)

    def boom(project):
        raise OSError("light manifests unreadable")

    monkeypatch.setattr(light_images, "current_lit_locations", boom)

    got = refs._location_reference_file(
        None,
        {"location_id": "temple_square", "path": str(base)},
    )

    assert Path(got) == base
