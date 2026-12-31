"""Published references must verify immutable prompt/media before ready/declaration."""
import hashlib
import json
from types import SimpleNamespace

import pytest
from PIL import Image

from app.services.plan_cinema import background_reference as reference


@pytest.fixture
def published(tmp_path):
    image = tmp_path / "f16-reference.png"
    Image.new("RGB", (32, 48), "brown").save(image)
    manifest = tmp_path / "f16-reference.json"
    prompt = "EXACTLY TWO horizontal frames. TWO OPPOSITE VIEWPOINTS OF ONE AND THE SAME LOCATION"
    record = {"location_code": "f16", "location_id": "room", "source_key": "old-camera",
              "passport_sha256": "same-passport", "version": 2,
              "reference_contract": reference.UNTEXTURED_REFERENCE_CONTRACT,
              "prompt": prompt, "topdown_prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
              "image_sha256": hashlib.sha256(image.read_bytes()).hexdigest()}
    manifest.write_text(json.dumps(record), encoding="utf-8")
    project = SimpleNamespace(meta={"published_location_references": {"f16": {"manifest": str(manifest), "path": str(image)}}})
    spec = {"location_code": "f16", "location_id": "room", "source_key": "new-camera",
            "passport_sha256": "same-passport", "reference_contract": reference.UNTEXTURED_REFERENCE_CONTRACT,
            "topdown_prompt_sha256": "new-prompt"}
    return project, spec, record, manifest, image


def test_valid_published_reference_keeps_original_checksums_and_classifies_without_mutation(published):
    project, spec, record, manifest, image = published
    before = (manifest.read_bytes(), image.read_bytes())
    info = reference.reference_info(project, {}, spec=spec)
    assert info["ready"] and info["geometry_ok"]
    assert info["layout"] == "two_views_9x16"
    assert info["sha256"] == record["image_sha256"]
    assert (manifest.read_bytes(), image.read_bytes()) == before


@pytest.mark.parametrize("fault", ["prompt", "png_checksum", "invalid_png"])
def test_corrupt_published_reference_fails_before_ready_or_declaration(published, monkeypatch, fault):
    project, spec, record, manifest, image = published
    if fault == "prompt":
        record["prompt"] += " changed without rehash"
        manifest.write_text(json.dumps(record), encoding="utf-8")
    else:
        image.write_bytes(b"not a PNG" * 10)
        if fault == "invalid_png":
            record["image_sha256"] = hashlib.sha256(image.read_bytes()).hexdigest()
            manifest.write_text(json.dumps(record), encoding="utf-8")
    from app.services.plan_cinema import reference_declaration
    def declaration(*_):
        pytest.fail("corrupt published reference reached classification")

    monkeypatch.setattr(reference_declaration, "declared_reference", declaration)
    with pytest.raises(ValueError, match="измен|повреж|промпт|PNG|образец"):
        reference.reference_info(project, {}, spec=spec)
