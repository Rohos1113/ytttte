"""S-04: безопасность импорта/экспорта fleet-бандлов (tar-slip, симлинки, лимиты)."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.db import session_scope
from app.fleet import bundle as bundle_svc
from app.models import Project


def _tar_bytes(
    files: list[tuple[str, bytes]],
    *,
    manifest: dict | None = None,
    extra: list[tarfile.TarInfo] | None = None,
    dirs: list[str] | None = None,
) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        m = manifest if manifest is not None else {"slug": "bundle-test", "topic": "T"}
        mbytes = json.dumps(m, ensure_ascii=False).encode("utf-8")
        info = tarfile.TarInfo(name="manifest.json")
        info.size = len(mbytes)
        tar.addfile(info, io.BytesIO(mbytes))
        for d in dirs or []:
            di = tarfile.TarInfo(name=d)
            di.type = tarfile.DIRTYPE
            tar.addfile(di)
        for name, content in files:
            ti = tarfile.TarInfo(name=name)
            ti.size = len(content)
            tar.addfile(ti, io.BytesIO(content))
        for ti in extra or []:
            tar.addfile(ti)
    return buf.getvalue()


def _evil_tar(linkname: str = "../outside") -> tarfile.TarInfo:
    ti = tarfile.TarInfo(name="data/link")
    ti.type = tarfile.SYMTYPE
    ti.linkname = linkname
    return ti


def _hardlink_tar() -> tarfile.TarInfo:
    ti = tarfile.TarInfo(name="data/hard")
    ti.type = tarfile.LNKTYPE
    ti.linkname = "data/x"
    return ti


async def _project_count() -> int:
    async with session_scope() as s:
        return int((await s.execute(select(func.count()).select_from(Project))).scalar_one())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_path",
    [
        "data/../../evil.txt",
        "data/sub/../../../evil.txt",
        "../evil.txt",
        "/tmp/evil.txt",
        "C:/evil.txt",
        "C:\\evil.txt",
        "data\\..\\..\\evil.txt",
        "data//evil.txt",
        "data/C:/evil.txt",
        "data/./evil.txt",
    ],
)
async def test_bundle_rejects_traversal_and_absolute_paths(bad_path: str, tmp_path: Path) -> None:
    blob = _tar_bytes([(bad_path, b"evil")])
    with pytest.raises(ValueError):
        async with session_scope() as s:
            await bundle_svc.import_project_bundle(s, blob)
    assert await _project_count() == 0
    # Ничего не должно появиться ни в data_dir, ни рядом с ним.
    assert not any(p.name == "evil.txt" for p in tmp_path.rglob("evil.txt"))


@pytest.mark.asyncio
async def test_bundle_rejects_symlinks_and_hardlinks(tmp_path: Path) -> None:
    for extra in [_evil_tar(), _hardlink_tar()]:
        blob = _tar_bytes([("data/ok.txt", b"ok")], extra=[extra])
        with pytest.raises(ValueError, match="non-regular"):
            async with session_scope() as s:
                await bundle_svc.import_project_bundle(s, blob)
    assert await _project_count() == 0
    # Из-за отклонения всего бандла не должно быть и частично записанных файлов.
    assert not list(tmp_path.rglob("ok.txt"))


@pytest.mark.asyncio
async def test_bundle_rejects_unknown_entries_and_duplicates(tmp_path: Path) -> None:
    blob = _tar_bytes([("evil.txt", b"x")])
    with pytest.raises(ValueError, match="unexpected entry"):
        async with session_scope() as s:
            await bundle_svc.import_project_bundle(s, blob)

    blob = _tar_bytes([("data/a.txt", b"1"), ("data/A.txt", b"2")])
    with pytest.raises(ValueError, match="duplicate"):
        async with session_scope() as s:
            await bundle_svc.import_project_bundle(s, blob)

    # NUL в tar-заголовке не представить, поэтому проверяем нормализатор напрямую.
    with pytest.raises(ValueError, match="NUL"):
        bundle_svc._normalize_member_name("data/x\x00.txt")


@pytest.mark.asyncio
async def test_bundle_rejects_manifest_slug_traversal(tmp_path: Path) -> None:
    for slug in ["../evil", "a/b", "a\\b", "C:evil", "..", "x" * 200]:
        blob = _tar_bytes([("data/a.txt", b"1")], manifest={"slug": slug})
        with pytest.raises(ValueError):
            async with session_scope() as s:
                await bundle_svc.import_project_bundle(s, blob)
    assert await _project_count() == 0


@pytest.mark.asyncio
async def test_bundle_enforces_member_and_size_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bundle_svc, "_MAX_MEMBER_BYTES", 64)
    blob = _tar_bytes([("data/big.bin", b"x" * 128)])
    with pytest.raises(ValueError, match="too large"):
        async with session_scope() as s:
            await bundle_svc.import_project_bundle(s, blob)

    monkeypatch.setattr(bundle_svc, "_MAX_MEMBER_BYTES", 1024)
    monkeypatch.setattr(bundle_svc, "_MAX_TOTAL_BYTES", 100)
    blob = _tar_bytes([("data/a.bin", b"x" * 60), ("data/b.bin", b"y" * 60)])
    with pytest.raises(ValueError, match="uncompressed"):
        async with session_scope() as s:
            await bundle_svc.import_project_bundle(s, blob)

    monkeypatch.setattr(bundle_svc, "_MAX_MEMBERS", 2)
    blob = _tar_bytes([("data/a.txt", b"1"), ("data/b.txt", b"2"), ("data/c.txt", b"3")])
    with pytest.raises(ValueError, match="too many members"):
        async with session_scope() as s:
            await bundle_svc.import_project_bundle(s, blob)


@pytest.mark.asyncio
async def test_bundle_enforces_manifest_and_blob_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bundle_svc, "_MAX_MANIFEST_BYTES", 64)
    blob = _tar_bytes([("data/a.txt", b"1")], manifest={"slug": "limit", "topic": "x" * 200})
    with pytest.raises(ValueError, match="manifest too large"):
        async with session_scope() as s:
            await bundle_svc.import_project_bundle(s, blob)

    monkeypatch.setattr(bundle_svc, "_MAX_MANIFEST_BYTES", 1024 * 1024)
    monkeypatch.setattr(bundle_svc, "_MAX_BUNDLE_BYTES", 10)
    blob = _tar_bytes([("data/a.txt", b"1")])
    with pytest.raises(ValueError, match="bundle too large"):
        async with session_scope() as s:
            await bundle_svc.import_project_bundle(s, blob)


@pytest.mark.asyncio
async def test_bundle_roundtrip_and_dot_dir_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.settings import settings

    slug = "bundle-roundtrip"
    data_dir = settings.data_dir / "videos" / slug
    (data_dir / "clips").mkdir(parents=True)
    (data_dir / "frame.txt").write_text("frame", encoding="utf-8")
    (data_dir / "clips" / "v1.mp4").write_bytes(b"ftypisom")

    async with session_scope() as s:
        proj = Project(slug=slug, topic="Roundtrip")
        s.add(proj)
        await s.flush()
        blob, filename = await bundle_svc.export_project_bundle(s, proj.id)
    assert filename.endswith("-fleet-bundle.tar.gz")
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        names = set(tar.getnames())
    assert names == {"manifest.json", "data/frame.txt", "data/clips/v1.mp4"}

    async with session_scope() as s:
        imported = await bundle_svc.import_project_bundle(s, blob)
        assert imported.slug == slug
        assert imported.meta.get("fleet_imported") is True
        assert (data_dir / "clips" / "v1.mp4").read_bytes() == b"ftypisom"

    # Сторонний упаковщик: ведущий "./" и явные записи каталогов.
    blob2 = _tar_bytes(
        [("./data/sub/a.txt", b"a")],
        manifest={"slug": "imported-dot", "topic": "Dot"},
        dirs=["./data/", "./data/sub/"],
    )
    async with session_scope() as s:
        proj2 = await bundle_svc.import_project_bundle(s, blob2)
        assert proj2.slug == "imported-dot"
        assert (settings.data_dir / "videos" / "imported-dot" / "sub" / "a.txt").read_bytes() == b"a"
