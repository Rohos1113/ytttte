from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from app.services.plan_cinema.image_prompt_refs_v2 import (
    ImagePromptV2Error,
    crop_sheet_panel,
    location_panel_reference,
)


def _sheet(path, color="red", size=(9, 7)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def _crop(path, cache, **kwargs):
    return crop_sheet_panel(path, cache_dir=cache, panel=kwargs.get("panel", 1),
                            position=kwargs.get("position", "top-left"),
                            cache_material=kwargs.get("material", "accepted-reference"))


def test_exact_cache_hit_skips_all_pil_work(tmp_path, monkeypatch):
    sheet = _sheet(tmp_path / "sheet.png")
    cache = tmp_path / "cache"
    first = _crop(sheet, cache)
    expected = first.read_bytes()
    with Image.open(first) as image:
        assert image.size == (4, 3)
    opened = Mock(side_effect=AssertionError("cache hit must not open PIL"))
    monkeypatch.setattr(Image, "open", opened)
    assert _crop(sheet, cache) == first
    assert first.read_bytes() == expected
    opened.assert_not_called()


def test_source_bytes_invalidate_with_same_size_and_mtime(tmp_path):
    sheet = _sheet(tmp_path / "sheet.png")
    cache = tmp_path / "cache"
    first = _crop(sheet, cache)
    original_stat = sheet.stat()
    import os
    _sheet(sheet, "blue")
    os.utime(sheet, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    second = _crop(sheet, cache)
    assert second != first
    with Image.open(second) as image:
        assert image.getpixel((0, 0)) == (0, 0, 255)


def test_corrupt_source_is_rejected_after_warm_cache(tmp_path):
    sheet = _sheet(tmp_path / "sheet.png")
    cache = tmp_path / "cache"
    _crop(sheet, cache)
    sheet.write_bytes(b"corrupt original")
    with pytest.raises(ImagePromptV2Error, match="invalid sheet image"):
        _crop(sheet, cache)


def test_reference_material_and_geometry_are_in_key(tmp_path):
    sheet = _sheet(tmp_path / "sheet.png")
    cache = tmp_path / "cache"
    first = _crop(sheet, cache)
    assert _crop(sheet, cache, material="new-reference") != first
    second = _crop(sheet, cache, panel=4, position="bottom-right")
    assert second != first
    with Image.open(second) as image:
        assert image.size == (5, 4)


@pytest.mark.parametrize("damage", ["png", "valid_wrong_png", "checksum", "missing_checksum", "non_ascii", "wrong_key"])
def test_corrupt_or_untrusted_cache_is_rebuilt(tmp_path, monkeypatch, damage):
    sheet = _sheet(tmp_path / "sheet.png")
    cache = tmp_path / "cache"
    target = _crop(sheet, cache)
    expected = target.read_bytes()
    checksum = target.with_suffix(".sha256")
    if damage == "png":
        target.write_bytes(b"broken PNG")
    elif damage == "valid_wrong_png":
        _sheet(target, "blue")
    elif damage == "checksum":
        checksum.write_text("malformed", encoding="ascii")
    elif damage == "missing_checksum":
        checksum.unlink()
    elif damage == "non_ascii":
        checksum.write_bytes(b"\xff\xfe")
    else:
        checksum.write_text("0" * 64 + checksum.read_text(encoding="ascii")[64:], encoding="ascii")
    opened = Mock(wraps=Image.open)
    monkeypatch.setattr(Image, "open", opened)
    assert _crop(sheet, cache) == target
    assert target.read_bytes() == expected
    opened.assert_called_once()
    assert not list(cache.glob("*.part"))


@pytest.mark.parametrize("panel,position", [(True, "top-left"), (0, "top-left"), (1, "bottom-right"), (1, "unknown")])
def test_geometry_validation_runs_before_cache_return(tmp_path, panel, position):
    sheet = _sheet(tmp_path / "sheet.png")
    cache = tmp_path / "cache"
    _crop(sheet, cache)
    with pytest.raises(ImagePromptV2Error):
        _crop(sheet, cache, panel=panel, position=position)


@pytest.mark.parametrize("damage", ["padding", "outside", "duplicate", "position"])
def test_location_validation_runs_before_cached_crop(tmp_path, damage):
    project = SimpleNamespace(data_dir=tmp_path)
    path = _sheet(tmp_path / "backgrounds" / "loc.png")
    panels = [{"panel": i + 1, "position": pos, "view_id": f"v{i + 1}"}
              for i, pos in enumerate(("top-left", "top-right", "bottom-left", "bottom-right"))]
    reference = {"layout": "2x2", "sheet_code": "loc", "sheet_panels": panels, "path": str(path)}
    location_panel_reference(project, reference, "v1")
    if damage == "padding":
        panels[0]["repeated_padding"] = True
    elif damage == "outside":
        reference["path"] = str(_sheet(tmp_path / "outside.png"))
    elif damage == "duplicate":
        panels[1]["view_id"] = "v1"
    else:
        panels[0]["position"] = "bottom-right"
    with pytest.raises(ImagePromptV2Error):
        location_panel_reference(project, reference, "v1")


@pytest.mark.parametrize("size", [(1, 7), (9, 1)])
def test_too_small_sheet_remains_rejected(tmp_path, size):
    sheet = _sheet(tmp_path / "sheet.png", size=size)
    with pytest.raises(ImagePromptV2Error, match="too small"):
        _crop(sheet, tmp_path / "cache")
