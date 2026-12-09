import base64
import hashlib
import json
from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from PIL import Image, UnidentifiedImageError

from app.bots import pay52_images


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("", ""),
        ("  ", ""),
        ("Низкое", "low"),
        (" Среднее ", "medium"),
        ("ВЫСОКОЕ", "high"),
        ("auto", "auto"),
        ("low", "low"),
        ("medium", "medium"),
        ("high", "high"),
        ("xhigh", "xhigh"),
        ("max", "max"),
        ("provider-specific", "provider-specific"),
    ],
)
def test_quality_only_translates_known_ui_labels(value, expected):
    assert pay52_images.normalize_quality(value) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("with_refs", [False, True])
@pytest.mark.parametrize(
    ("quality", "expected"),
    [
        ("Среднее", "medium"),
        ("Высокое", "high"),
        ("xhigh", "xhigh"),
        (None, None),
        ("", None),
    ],
)
async def test_transport_uses_normalized_quality(monkeypatch, tmp_path, with_refs, quality, expected):
    calls = []

    class Response:
        status_code = 200

        def json(self):
            return {"data": [{"b64_json": base64.b64encode(b"image-bytes").decode()}]}

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, **kwargs):
            calls.append((url, kwargs))
            return Response()

    monkeypatch.setattr(pay52_images.httpx, "AsyncClient", Client)
    monkeypatch.setattr(pay52_images, "_headers", lambda **kwargs: {})
    monkeypatch.setattr(pay52_images, "_base_url", lambda: "https://mock.invalid")
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"ref")
    raw, url = await pay52_images._post_once(
        prompt="test",
        payload_size="1536x1024",
        model_slug="gpt-image-2",
        quality=quality,
        refs=[ref] if with_refs else [],
        timeout=1,
    )
    assert raw == b"image-bytes"
    assert url == ""
    assert len(calls) == 1
    endpoint, kwargs = calls[0]
    payload = kwargs["data" if with_refs else "json"]
    assert endpoint.endswith("/images/edits" if with_refs else "/images/generations")
    if expected is None:
        assert "quality" not in payload
    else:
        assert payload["quality"] == expected


def _png(size):
    buffer = BytesIO()
    Image.new("RGB", size, "brown").save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.mark.parametrize(
    "actual",
    [
        (2560, 1440),
        (2560, 1441),
        (2560, 1439),
        (2561, 1440),
        (2559, 1440),
        (2559, 1439),
        (2559, 1441),
        (2561, 1439),
        (2561, 1441),
    ],
)
def test_response_size_matches_explicit_one_pixel_rounding(actual):
    assert pay52_images.response_size_matches(actual, (2560, 1440))


@pytest.mark.parametrize("actual", [(2560, 1442), (2562, 1440), (2048, 2048), (0, 1440), (2560, -1)])
def test_response_size_matches_rejects_larger_or_invalid_dimensions(actual):
    assert not pay52_images.response_size_matches(actual, (2560, 1440))


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["gpt-image-2", "gpt-image-2.6-sunburst"])
@pytest.mark.parametrize("actual", [(2560, 1441), (2559, 1439), (2561, 1441)])
async def test_common_adapter_accepts_rounding_without_changing_pixels_or_request(
    tmp_path, monkeypatch, model, actual
):
    output = tmp_path / "image.png"
    raw = _png(actual)
    post = AsyncMock(return_value=(raw, "provider-result"))
    monkeypatch.setattr(pay52_images, "_post_once", post)
    result = await pay52_images.generate_image(
        "one still",
        output,
        model_slug=model,
        aspect_ratio="16:9",
        resolution="2K",
        quality="high",
        moderation_retry=False,
    )
    assert result.file_path == output
    assert output.read_bytes() == raw
    with Image.open(output) as image:
        assert image.size == actual
    assert post.await_count == 1
    assert post.await_args.kwargs["payload_size"] == "2560x1440"
    assert post.await_args.kwargs["model_slug"] == model
    assert not output.with_name("image.png.rejected").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("actual", [(2560, 1442), (2562, 1440), (2048, 2048)])
async def test_common_adapter_still_rejects_large_mismatch_and_preserves_old_and_paid_bytes(
    tmp_path, monkeypatch, actual
):
    output = tmp_path / "image.png"
    output.write_bytes(b"previous-image")
    raw = _png(actual)
    post = AsyncMock(return_value=(raw, ""))
    monkeypatch.setattr(pay52_images, "_post_once", post)
    with pytest.raises(pay52_images.ResponseContractMismatchError, match="не принято"):
        await pay52_images.generate_image(
            "one still",
            output,
            model_slug="gpt-image-2",
            aspect_ratio="16:9",
            resolution="2K",
            moderation_retry=False,
        )
    assert output.read_bytes() == b"previous-image"
    assert output.with_name("image.png.rejected").read_bytes() == raw
    assert post.await_count == 1


@pytest.mark.asyncio
async def test_common_adapter_rejects_corrupt_image_without_overwriting_old_file(tmp_path, monkeypatch):
    output = tmp_path / "image.png"
    output.write_bytes(b"previous-image")
    post = AsyncMock(return_value=(b"corrupt image bytes" * 8, ""))
    monkeypatch.setattr(pay52_images, "_post_once", post)
    with pytest.raises(UnidentifiedImageError):
        await pay52_images.generate_image(
            "one still",
            output,
            model_slug="gpt-image-2",
            aspect_ratio="16:9",
            resolution="2K",
            moderation_retry=False,
        )
    assert output.read_bytes() == b"previous-image"
    assert post.await_count == 1


@pytest.mark.asyncio
async def test_output_rounding_tolerance_does_not_relax_request_size_validation(tmp_path, monkeypatch):
    post = AsyncMock()
    monkeypatch.setattr(pay52_images, "_post_once", post)
    with pytest.raises(ValueError, match="не совпадают"):
        await pay52_images.generate_image(
            "one still",
            tmp_path / "image.png",
            model_slug="gpt-image-2",
            aspect_ratio="16:9",
            resolution="2K",
            size="2560x1441",
            moderation_retry=False,
        )
    post.assert_not_awaited()


@pytest.mark.asyncio
async def test_separate_rejected_calls_keep_all_paid_bytes_and_request_manifests(tmp_path, monkeypatch):
    output = tmp_path / "image.png"
    output.write_bytes(b"previous-image")
    ref = tmp_path / "ref.png"
    ref.write_bytes(_png((24, 16)))
    raws = [_png((2560, 1442)), _png((2562, 1440))]
    post = AsyncMock(side_effect=[(raw, "") for raw in raws])
    monkeypatch.setattr(pay52_images, "_post_once", post)
    for index in range(2):
        with pytest.raises(pay52_images.ResponseContractMismatchError):
            await pay52_images.generate_image(
                f"EXACT PROMPT {index}",
                output,
                model_slug="gpt-image-2.6-sunburst",
                aspect_ratio="16:9",
                resolution="2K",
                quality="Высокое",
                reference_images=[ref],
                moderation_retry=False,
                project_id=4,
            )
    rejected = list(tmp_path.glob("*.rejected"))
    assert len(rejected) == 2
    assert post.await_count == 2  # Two explicit calls, no automatic paid retry.
    assert output.read_bytes() == b"previous-image"
    assert {path.read_bytes() for path in rejected} == set(raws)
    records = [
        json.loads(path.with_name(path.name + ".json").read_text(encoding="utf-8")) for path in rejected
    ]
    assert {record["prompt"] for record in records} == {"EXACT PROMPT 0", "EXACT PROMPT 1"}
    for path, record in zip(rejected, records, strict=True):
        assert record["expected"] == [2560, 1440]
        assert record["actual"] in [[2560, 1442], [2562, 1440]]
        assert record["requested_model"] == record["api_model"] == "gpt-image-2.6-sunburst"
        assert record["resolution"] == "2K" and record["quality"] == "high"
        assert record["raw_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert record["references"] == [
            {"path": str(ref), "sha256": hashlib.sha256(ref.read_bytes()).hexdigest()}
        ]
        assert record["project_id"] == 4 and record["created_at"]
