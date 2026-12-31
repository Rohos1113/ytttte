"""Глобальные settings Outsee Create (не project-scoped)."""

from __future__ import annotations

from pathlib import Path

from app.web.routers import outsee_create as oc


def test_default_settings_keys(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(oc.settings, "data_dir", tmp_path)
    s = oc._load_settings()
    assert s["media_type"] == "image"
    assert s["image_slug"] == "gpt-image-2"
    assert s["video_slug"] == "sora-2"
    assert s["audio_slug"] == "kie:suno-music"
    assert "prompt" in s


def test_settings_roundtrip(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(oc.settings, "data_dir", tmp_path)
    saved = oc._save_settings(
        {
            "media_type": "video",
            "video_slug": "kling-2-6",
            "aspect": "9:16",
            "duration": "10",
        }
    )
    assert saved["media_type"] == "video"
    assert saved["video_slug"] == "kling-2-6"
    assert saved["aspect"] == "9:16"
    again = oc._load_settings()
    assert again["video_slug"] == "kling-2-6"
    assert again["duration"] == "10"
    assert (tmp_path / "outsee_create_settings.json").is_file()


def test_download_media_local_video(tmp_path: Path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setattr(oc.settings, "data_dir", tmp_path)
    video_file = tmp_path / "generations" / "sample_video.mp4"
    video_file.parent.mkdir(parents=True)
    video_content = b"\x00\x00\x00\x20ftypisom" + b"dummy video payload"
    video_file.write_bytes(video_content)

    app = FastAPI()
    app.include_router(oc.router, prefix="/api")
    client = TestClient(app)

    r = client.get(
        "/api/outsee-create/download",
        params={"path": str(video_file), "format": "mp4", "filename": "видео_1"},
    )
    assert r.status_code == 200
    assert r.headers["content-type"] == "video/mp4"
    assert "attachment" in r.headers["content-disposition"]
    assert "filename=" in r.headers["content-disposition"]
    assert r.content == video_content


def test_download_media_via_url_files_param(tmp_path: Path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setattr(oc.settings, "data_dir", tmp_path)
    video_file = tmp_path / "generations" / "stream_video.mp4"
    video_file.parent.mkdir(parents=True)
    video_content = b"\x00\x00\x00\x20ftypisom" + b"file param content"
    video_file.write_bytes(video_content)

    app = FastAPI()
    app.include_router(oc.router, prefix="/api")
    client = TestClient(app)

    r = client.get(
        "/api/outsee-create/download",
        params={"url": f"/api/files?path={video_file}", "format": "mp4", "filename": "sample"},
    )
    assert r.status_code == 200
    assert r.headers["content-type"] == "video/mp4"
    assert r.content == video_content


def test_download_generation_url_and_bare_name(tmp_path: Path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setattr(oc.settings, "data_dir", tmp_path)
    video_file = tmp_path / "generations" / "tenants" / "t1" / "gen.mp4"
    video_file.parent.mkdir(parents=True)
    video_file.write_bytes(b"\x00\x00\x00\x20ftypisom" + b"generation")

    app = FastAPI()
    app.include_router(oc.router, prefix="/api")
    client = TestClient(app)
    r = client.get(
        "/api/outsee-create/download",
        params={"url": "/api/generations/tenants/t1/gen.mp4", "format": "mp4"},
    )
    assert r.status_code == 200
    assert r.content.endswith(b"generation")


def test_download_blocks_files_outside_data_roots(tmp_path: Path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setattr(oc.settings, "data_dir", tmp_path / "data")
    (tmp_path / "data").mkdir()
    secret = tmp_path / ".env"
    secret.write_text("SECRET=super-secret\n", encoding="utf-8")
    readme = tmp_path / "README.md"
    readme.write_text("# repo\n", encoding="utf-8")
    (tmp_path / "data" / "library").mkdir()
    library = tmp_path / "data" / "library" / "prompt.txt"
    library.write_text("private prompt", encoding="utf-8")
    (tmp_path / "data" / "generations").mkdir()
    symlink = tmp_path / "data" / "generations" / "leak.mp4"
    try:
        symlink.symlink_to(secret)
    except OSError:
        symlink = None

    app = FastAPI()
    app.include_router(oc.router, prefix="/api")
    client = TestClient(app)

    for raw in [
        str(secret),
        str(readme),
        str(library),
        "../.env",
        "..\\..\\README.md",
    ]:
        r = client.get("/api/outsee-create/download", params={"path": raw, "format": "mp4"})
        assert r.status_code in {400, 404}, raw
        assert b"super-secret" not in r.content
        assert b"# repo" not in r.content
    if symlink is not None:
        r = client.get(
            "/api/outsee-create/download",
            params={"path": str(symlink), "format": "mp4"},
        )
        assert r.status_code in {400, 404}
        assert b"super-secret" not in r.content


def test_download_blocks_ssrf_urls(tmp_path: Path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setattr(oc.settings, "data_dir", tmp_path)
    app = FastAPI()
    app.include_router(oc.router, prefix="/api")
    client = TestClient(app)

    for u in [
        "http://127.0.0.1:8765/api/health",
        "http://localhost:8765/api/health",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
        "http://[::1]/",
        "file:///C:/Windows/win.ini",
        "http://example.com@127.0.0.1/",
    ]:
        r = client.get("/api/outsee-create/download", params={"url": u, "format": "png"})
        assert r.status_code == 400, u


def test_download_public_url_uses_safe_fetch(tmp_path: Path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setattr(oc.settings, "data_dir", tmp_path)
    calls: list[str] = []

    payload = b"\x00\x00\x00\x20ftypisom" + b"remote video bytes"

    async def fake_fetch(url: str, **kwargs):
        calls.append(url)
        return payload, url, "video/mp4"

    monkeypatch.setattr(oc, "fetch_public_bytes", fake_fetch)
    app = FastAPI()
    app.include_router(oc.router, prefix="/api")
    client = TestClient(app)

    r = client.get(
        "/api/outsee-create/download",
        params={"url": "https://cdn.example.com/a.mp4", "format": "mp4", "filename": "pic"},
    )
    assert r.status_code == 200
    assert calls == ["https://cdn.example.com/a.mp4"]
    assert r.headers["content-type"] == "video/mp4"
    assert r.content == payload

