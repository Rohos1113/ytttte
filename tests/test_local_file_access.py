"""Whitelist локальных медиа (S-02/S-03) и проверка арендатора поверх него."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from app.services.local_file_access import (
    LocalFileAccessError,
    LocalFileNotFound,
    assert_local_readable,
    resolve_existing_local_file,
    resolve_files_url_path,
    resolve_generation_url_path,
    resolve_internal_media_url,
)
from app.services.tenant import tenant_scope


@pytest.fixture
def data_tree(tmp_path):
    (tmp_path / "generations" / "tenants" / "t1").mkdir(parents=True)
    (tmp_path / "videos" / "slug").mkdir(parents=True)
    (tmp_path / "tenants" / "t1").mkdir(parents=True)
    (tmp_path / "batches" / "b1").mkdir(parents=True)
    (tmp_path / "library").mkdir()
    return tmp_path


def test_allowed_roots_and_traversal(data_tree):
    gen = data_tree / "generations" / "tenants" / "t1" / "gen.png"
    gen.write_bytes(b"png")
    assert resolve_existing_local_file(str(gen), data_dir=data_tree) == gen.resolve()

    for raw in [
        "../.env",
        "..\\..\\README.md",
        "generations/../../.env",
        "generations/tenants/t1/../../../.env",
    ]:
        with pytest.raises(LocalFileAccessError, match="traversal|вне"):
            resolve_existing_local_file(raw, data_dir=data_tree)


def test_rejects_outside_roots_and_metadata(data_tree):
    secret = data_tree / ".env"
    secret.write_text("SECRET=1")
    state = data_tree / "state.db"
    state.write_text("db")
    lib = data_tree / "library" / "prompt.txt"
    lib.write_text("prompt")
    readme = data_tree.parent / "README.md"
    readme.write_text("readme")

    for raw in [str(secret), str(state), str(lib), str(readme)]:
        with pytest.raises(LocalFileAccessError) as ei:
            resolve_existing_local_file(raw, data_dir=data_tree)
        assert ei.value.status_code == 400
        assert not isinstance(ei.value, LocalFileNotFound)


def test_rejects_unc_ads_drive_relative_nul(data_tree):
    for raw in [
        "//server/share/file.png",
        "\\\\server\\share\\file.png",
        "generations/file.png:secret",
        "generations/file.png\x00.png",
        "C:relative.png",
    ]:
        with pytest.raises(LocalFileAccessError, match="запрещён|недопустимый|NUL"):
            resolve_existing_local_file(raw, data_dir=data_tree)


def test_bare_name_only_looks_in_generations(data_tree):
    gen = data_tree / "generations" / "same.png"
    gen.write_bytes(b"gen")
    lib = data_tree / "library" / "same.png"
    lib.write_bytes(b"lib")

    assert resolve_existing_local_file("same.png", data_dir=data_tree) == gen.resolve()

    # `library/same.png` не должен «схлопываться» в generations/same.png.
    with pytest.raises(LocalFileNotFound):
        resolve_existing_local_file("library/same.png", data_dir=data_tree)


def test_relative_data_prefix_from_cwd(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    gen = data_root / "generations" / "legacy.png"
    gen.parent.mkdir(parents=True)
    gen.write_bytes(b"legacy")
    monkeypatch.chdir(tmp_path)

    # Легаси-форма из корня репозитория: `data/generations/...`.
    assert (
        resolve_existing_local_file("data/generations/legacy.png", data_dir=data_root)
        == gen.resolve()
    )
    with pytest.raises(LocalFileAccessError):
        resolve_existing_local_file("data/../.env", data_dir=data_root)


def test_missing_inside_is_404_but_outside_is_400(data_tree):
    with pytest.raises(LocalFileNotFound):
        resolve_existing_local_file("generations/nope.png", data_dir=data_tree)
    outside = data_tree.parent / "outside.png"
    outside.write_bytes(b"x")
    with pytest.raises(LocalFileAccessError) as ei:
        resolve_existing_local_file(str(outside), data_dir=data_tree)
    assert ei.value.status_code == 400


def test_symlink_escape_is_rejected(data_tree):
    outside = data_tree.parent / "outside.png"
    outside.write_bytes(b"secret")
    link = data_tree / "generations" / "leak.png"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlink недоступен")
    with pytest.raises(LocalFileAccessError) as ei:
        resolve_existing_local_file(str(link), data_dir=data_tree)
    assert ei.value.status_code == 400


def test_generation_url_path(data_tree):
    gen = data_tree / "generations" / "tenants" / "t1" / "gen.mp4"
    gen.write_bytes(b"mp4")
    assert (
        resolve_generation_url_path(
            "http://localhost:8765/api/generations/tenants/t1/gen.mp4", data_dir=data_tree
        )
        == gen.resolve()
    )

    for bad in [
        "/api/other/x",
        "/api/generations/tenants/t1/%2e%2e/%2e%2e/%2e%2e/.env",
        "/api/generations/..%2f..%2f.env",
        "/api/generations/C:/Windows/win.ini",
        "/api/generations/%5C%5Cserver%5Cshare%5Cx.png",
        "/api/generations/",
    ]:
        with pytest.raises(LocalFileAccessError):
            resolve_generation_url_path(bad, data_dir=data_tree)

    with pytest.raises(LocalFileNotFound):
        resolve_generation_url_path("/api/generations/tenants/t1/nope.mp4", data_dir=data_tree)


def test_files_url_path(data_tree):
    video = data_tree / "videos" / "slug" / "final.mp4"
    video.write_bytes(b"mp4")
    from urllib.parse import quote

    url = f"/api/files?path={quote(str(video))}"
    assert resolve_files_url_path(url, data_dir=data_tree) == video.resolve()
    assert resolve_files_url_path(f"/api/files/?path={quote(str(video))}", data_dir=data_tree) == video.resolve()

    for bad in [
        "/api/files",
        "/api/files?path=",
        "/api/files?path=..%2F.env",
        f"/api/files?path={quote(str(data_tree / 'library' / 'prompt.txt'))}",
        f"/api/other?path={quote(str(video))}",
    ]:
        with pytest.raises(LocalFileAccessError):
            resolve_files_url_path(bad, data_dir=data_tree)


@pytest.mark.asyncio
async def test_internal_media_urls(data_tree):
    gen = data_tree / "generations" / "tenants" / "t1" / "gen.png"
    gen.write_bytes(b"png")

    assert (
        await resolve_internal_media_url(None, "/api/generations/tenants/t1/gen.png", data_dir=data_tree)
        == gen.resolve()
    )
    assert (
        await resolve_internal_media_url(None, f"/api/files?path={gen}", data_dir=data_tree)
        == gen.resolve()
    )

    art_file = data_tree / "videos" / "slug" / "art.mp4"
    art_file.write_bytes(b"mp4")

    class _Result:
        def __init__(self, art):
            self._art = art

        def scalar_one_or_none(self):
            return self._art

    class _Session:
        def __init__(self, art):
            self.art = art

        async def execute(self, _stmt):
            return _Result(self.art)

    ok = await resolve_internal_media_url(
        _Session(SimpleNamespace(uuid="art-1", path=str(art_file))),
        "/api/artifacts/art-1/file",
        data_dir=data_tree,
    )
    assert ok == art_file.resolve()

    with pytest.raises(LocalFileNotFound):
        await resolve_internal_media_url(
            _Session(None), "/api/artifacts/missing/file", data_dir=data_tree
        )
    with pytest.raises(LocalFileAccessError) as ei:
        await resolve_internal_media_url(
            _Session(SimpleNamespace(uuid="art-1", path=str(data_tree / ".env"))),
            "/api/artifacts/art-1/file",
            data_dir=data_tree,
        )
    assert ei.value.status_code == 400
    assert not isinstance(ei.value, LocalFileNotFound)
    with pytest.raises(LocalFileAccessError):
        await resolve_internal_media_url(None, "/api/artifacts/not valid/file", data_dir=data_tree)
    with pytest.raises(LocalFileAccessError):
        await resolve_internal_media_url(None, "/api/unknown/x", data_dir=data_tree)


@pytest.mark.asyncio
async def test_assert_local_readable_maps_foreign_to_404(data_tree, monkeypatch):
    from app.settings import settings

    monkeypatch.setattr(settings, "data_dir", data_tree)
    t1, t2 = str(uuid.uuid4()), str(uuid.uuid4())
    own = data_tree / "generations" / "tenants" / t1 / "gen.png"
    foreign = data_tree / "generations" / "tenants" / t2 / "gen.png"
    own.parent.mkdir(parents=True, exist_ok=True)
    foreign.parent.mkdir(parents=True, exist_ok=True)
    own.write_bytes(b"own")
    foreign.write_bytes(b"foreign")

    with tenant_scope(t1):
        await assert_local_readable(None, own)
        with pytest.raises(LocalFileNotFound):
            await assert_local_readable(None, foreign)

    # Владелец (нет арендатора) видит любой файл в whitelist.
    await assert_local_readable(None, foreign)


@pytest.mark.asyncio
async def test_assert_local_readable_checks_project_slug(data_tree, monkeypatch):
    from app.settings import settings

    monkeypatch.setattr(settings, "data_dir", data_tree)
    t1 = str(uuid.uuid4())
    video = data_tree / "videos" / "secret-slug" / "final.mp4"
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"mp4")

    class _R:
        def __init__(self, row):
            self._row = row

        def first(self):
            return self._row

    class _S:
        def __init__(self, row):
            self.row = row

        async def execute(self, _stmt):
            return _R(self.row)

    with tenant_scope(t1):
        with pytest.raises(LocalFileNotFound):
            await assert_local_readable(_S(None), video)
        # «RLS вернула строку проекта» → свой проект, файл доступен.
        await assert_local_readable(_S((1,)), video)
