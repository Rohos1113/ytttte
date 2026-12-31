"""S-05: песочница и токен локального fleet-agent API."""

from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.settings import settings
from app.web.api import create_app
from app.web.routers import fleet as fleet_router

AUTH = {"Authorization": "Bearer test-token"}


@pytest_asyncio.fixture
async def client(monkeypatch):
    monkeypatch.setattr(settings, "fleet_agent_token", "test-token")
    # FLEET_ENABLED=false не должен блокировать локальные ручки (ручной режим).
    monkeypatch.setattr(settings, "fleet_enabled", False)
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def test_safe_path_rejects_escapes(tmp_path) -> None:
    base = tmp_path / "data"
    base.mkdir()
    (tmp_path / "data-evil").mkdir()
    (tmp_path / "data-evil" / "x.txt").write_text("x", encoding="utf-8")
    (base / "sub").mkdir()
    (base / "sub" / "ok.txt").write_text("ok", encoding="utf-8")

    assert fleet_router._safe_path(base, "sub/ok.txt") == (base / "sub" / "ok.txt").resolve()
    assert fleet_router._safe_path(base, ".") == base.resolve()

    for bad in [
        "../data-evil/x.txt",
        "sub/../../data-evil/x.txt",
        "..\\data-evil\\x.txt",
        "/etc/passwd",
        "C:/Windows/win.ini",
        "C:\\Windows\\win.ini",
        "//server/share/x",
        "sub/x\x00.txt",
        "sub/ok.txt:stream",
    ]:
        with pytest.raises(Exception) as exc:
            fleet_router._safe_path(base, bad)
        assert getattr(exc.value, "status_code", None) == 400, bad


async def test_local_file_api_lists_only_data_root(client, tmp_path) -> None:
    (settings.data_dir / "videos" / "demo").mkdir(parents=True)
    (settings.data_dir / "videos" / "demo" / "a.txt").write_text("a", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("# repo", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=repo-secret\n", encoding="utf-8")

    res = await client.get("/api/fleet/local/files", headers=AUTH)
    assert res.status_code == 200, res.text
    names = {e["name"] for e in res.json()["entries"]}
    assert "videos" in names
    assert "AGENTS.md" not in names
    assert ".env" not in names
    assert "state.db" in names  # data_dir-корень, не репозиторий

    # Корень репозитория и его .env больше не достижимы.
    for path in ["../.env", "..\\\\.env", "/etc/passwd", "C:/Windows/win.ini"]:
        r = await client.get("/api/fleet/local/files/content", params={"path": path}, headers=AUTH)
        assert r.status_code in {400, 404}, (path, r.status_code, r.text)


async def test_local_file_api_legit_roundtrip(client) -> None:
    (settings.data_dir / "videos" / "proj").mkdir(parents=True)
    (settings.data_dir / "videos" / "proj" / "frame.txt").write_text("frame-body", encoding="utf-8")

    r = await client.get(
        "/api/fleet/local/files/content",
        params={"path": "videos/proj/frame.txt"},
        headers=AUTH,
    )
    assert r.status_code == 200 and r.json()["content"] == "frame-body"

    r = await client.get(
        "/api/fleet/local/files/download",
        params={"path": "videos/proj/frame.txt"},
        headers=AUTH,
    )
    assert r.status_code == 200 and r.content == b"frame-body"

    r = await client.post(
        "/api/fleet/local/files/upload",
        params={"path": "videos/proj/new.txt"},
        files={"file": ("new.txt", b"new-body")},
        headers=AUTH,
    )
    assert r.status_code == 200, r.text
    assert r.json()["size"] == 8
    assert (settings.data_dir / "videos" / "proj" / "new.txt").read_bytes() == b"new-body"

    r = await client.delete(
        "/api/fleet/local/files", params={"path": "videos/proj/new.txt"}, headers=AUTH
    )
    assert r.status_code == 200
    assert not (settings.data_dir / "videos" / "proj" / "new.txt").exists()


async def test_local_file_api_blocks_env_content_view(client) -> None:
    (settings.data_dir / ".env").write_text("SECRET=test\n", encoding="utf-8")
    r = await client.get("/api/fleet/local/files/content", params={"path": ".env"}, headers=AUTH)
    assert r.status_code == 415


async def test_local_upload_limit_and_cleanup(client, monkeypatch) -> None:
    monkeypatch.setattr(fleet_router, "_MAX_UPLOAD_BYTES", 16)
    target = settings.data_dir / "videos" / "over.bin"
    target.parent.mkdir(parents=True, exist_ok=True)

    r = await client.post(
        "/api/fleet/local/files/upload",
        params={"path": "videos/over.bin"},
        files={"file": ("over.bin", b"x" * 17)},
        headers=AUTH,
    )
    assert r.status_code == 413
    assert not target.exists(), "недописанный файл остался после отказа"

    r = await client.post(
        "/api/fleet/local/files/upload",
        params={"path": "videos/over.bin"},
        files={"file": ("over.bin", b"x" * 16)},
        headers=AUTH,
    )
    assert r.status_code == 200, r.text
    assert target.read_bytes() == b"x" * 16


async def test_local_delete_cannot_remove_data_root_or_escape(client) -> None:
    r = await client.delete("/api/fleet/local/files", params={"path": "."}, headers=AUTH)
    assert r.status_code == 400
    assert settings.data_dir.exists()

    r = await client.delete(
        "/api/fleet/local/files", params={"path": "../outside.txt"}, headers=AUTH
    )
    assert r.status_code == 400


async def test_local_upload_rejects_root_and_directory(client) -> None:
    (settings.data_dir / "videos").mkdir(parents=True, exist_ok=True)
    r = await client.post(
        "/api/fleet/local/files/upload",
        params={"path": "."},
        files={"file": ("x.bin", b"x")},
        headers=AUTH,
    )
    assert r.status_code == 400
    r = await client.post(
        "/api/fleet/local/files/upload",
        params={"path": "videos"},
        files={"file": ("x.bin", b"x")},
        headers=AUTH,
    )
    assert r.status_code == 400


async def test_symlink_inside_data_cannot_escape(client, tmp_path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("outside-secret", encoding="utf-8")
    link = settings.data_dir / "link.txt"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this machine")
    r = await client.get(
        "/api/fleet/local/files/content", params={"path": "link.txt"}, headers=AUTH
    )
    assert r.status_code == 400
