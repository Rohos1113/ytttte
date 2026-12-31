"""Per-model Outsee / kie routing."""

from __future__ import annotations

from app.services.media_route import (
    canonical_media_id,
    image_provider_for,
    video_provider_for,
)


def test_aliases_slow_gpt_image() -> None:
    assert canonical_media_id("gpt-image-2") == "gpt-image-2"
    assert canonical_media_id("gpt_image_2") == "gpt-image-2"
    assert canonical_media_id("gpt-image-2-vip") == "gpt-image-2"
    assert canonical_media_id("gpt_image_2_vip") == "gpt-image-2"


def test_image_known_ids_route_outsee(monkeypatch) -> None:
    monkeypatch.setenv("IMAGE_PROVIDER", "outsee")
    import app.services.media_route as mr
    import app.settings as settings_mod
    from app.settings import Settings

    s = Settings()
    monkeypatch.setattr(settings_mod, "settings", s)
    monkeypatch.setattr(mr, "settings", s)
    assert image_provider_for("gpt-image-2") == "outsee"
    assert image_provider_for("nano-banana-2") == "outsee"
    assert image_provider_for("gpt-image-1.5") == "outsee"
    assert image_provider_for("nano_banana_2_lite") == "outsee"
    assert image_provider_for("nano-banana-pro") == "outsee"
    assert image_provider_for("nano-banana") == "outsee"


def test_image_kie_ids_route_kie(monkeypatch) -> None:
    monkeypatch.setenv("IMAGE_PROVIDER", "outsee")
    import app.services.media_route as mr
    import app.settings as settings_mod
    from app.settings import Settings

    s = Settings()
    monkeypatch.setattr(settings_mod, "settings", s)
    monkeypatch.setattr(mr, "settings", s)
    assert image_provider_for("flux-2-pro") == "kie"
    assert image_provider_for("seedream-5-pro") == "kie"
    assert image_provider_for("qwen3-image") == "kie"
    assert image_provider_for("qwen3_image") == "kie"


def test_pay52_seedream55_and_nano3_route_pay52(monkeypatch) -> None:
    monkeypatch.setenv("IMAGE_PROVIDER", "outsee")
    from app.settings import settings

    monkeypatch.setattr(settings, "pay52_seedream_key", "test-seedream")
    monkeypatch.setattr(settings, "pay52_banana_key", "test-banana")
    monkeypatch.setattr(settings, "image_provider", "outsee")
    assert image_provider_for("seedream-5.5") == "pay52"
    assert image_provider_for("seedream-5-5") == "pay52"
    assert image_provider_for("gemini-nano-banana-3") == "pay52"
    assert image_provider_for("nano-banana-3") == "pay52"


def test_video_veo_outsee_kling_kie(monkeypatch) -> None:
    monkeypatch.setenv("VIDEO_PROVIDER", "outsee")
    import app.services.media_route as mr
    import app.settings as settings_mod
    from app.settings import Settings

    s = Settings()
    monkeypatch.setattr(settings_mod, "settings", s)
    monkeypatch.setattr(mr, "settings", s)
    assert video_provider_for("veo-3-1-lite") == "outsee"
    assert video_provider_for("veo_3_1_fast") == "outsee"
    assert video_provider_for("kling-2-6") == "kie"
    assert video_provider_for("kling_2_6") == "kie"
    assert video_provider_for("sora-2") == "outsee"
