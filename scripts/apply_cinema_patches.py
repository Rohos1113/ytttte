"""Применить манифест точечных патчей к проекту plan_cinema.

Запускать при остановленном backend: скрипт открывает собственную сессию и
либо коммитит весь батч, либо откатывает его целиком при любой ошибке.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from app.db import SessionLocal
from app.models import Project
from app.services.plan_cinema.patch_repair import (
    PatchError,
    apply_manifest,
    verify_manifest,
)


async def run(project_id: int, manifest_path: Path, out_path: Path | None, dry_run: bool) -> int:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    result: dict | None = None
    async with SessionLocal() as session:
        project = await session.get(Project, project_id)
        if project is None:
            print(f"проект {project_id} не найден", file=sys.stderr)
            return 2
        try:
            report = await apply_manifest(session, project, manifest, dry_run=dry_run)
            result = report.as_dict()
            if dry_run:
                await session.rollback()
            else:
                await session.commit()
        except (PatchError, ValueError, TypeError) as exc:
            await session.rollback()
            print(f"ПАТЧ НЕ ПРИМЕНЁН: {exc}", file=sys.stderr)
            return 1
        except Exception:
            await session.rollback()
            raise
    verification_problems: list[str] = []
    if not dry_run:
        # Отдельная сессия обязательно: проверяем именно то, что уже
        # закоммичено, а не объекты в памяти писавшей сессии.
        async with SessionLocal() as read_session:
            fresh_project = await read_session.get(Project, project_id)
            verification_problems = await verify_manifest(
                read_session, fresh_project, manifest
            )
    result["verification"] = {
        "ok": not verification_problems,
        "problems": verification_problems,
    }
    payload = json.dumps(result, ensure_ascii=False, indent=2)
    if out_path is not None:
        out_path.write_text(payload, encoding="utf-8")
    if verification_problems:
        print(payload)
        print(
            f"ПАТЧ НЕ ПОДТВЕРЖДЁН: {len(verification_problems)} расхождений(й): "
            + "; ".join(verification_problems[:20]),
            file=sys.stderr,
        )
        return 3
    print(payload)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", type=int, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    return asyncio.run(run(args.project, args.manifest, args.out, args.dry_run))


if __name__ == "__main__":
    raise SystemExit(main())
