#!/usr/bin/env python3
"""Перенос legacy-привязок промтов из ``data.config.promptSlots`` в канон.

Канон привязок промтов узла — ``meta.prompt_slot_variants[node_id][slot]``;
``meta.custom_prompts`` — свои тексты нод. Старые графы хранили слоты в
``nodes[].data.config.promptSlots``; автозапуск/сохранение графа теперь
переносит их в канон (``sync_prompt_slots_into_graph``).

Правила этой миграции:
* по умолчанию dry-run: БД открывается только на чтение, ничего не пишется;
  для записи нужен ``--apply``;
* для каждого проекта уникальные legacy-слоты переносятся в
  ``meta.prompt_slot_variants``; при конфликте значений побеждает config
  (в отличие от автосейва, где побеждает канон); ключи канона, которых нет в
  legacy, сохраняются;
* ``promptSlots`` снимается с узлов; пустой после снятия ``config`` удаляется;
  остальные поля ``config`` (modelId и т.п.) и все прочие ключи ``meta``
  остаются как были;
* состав, порядок и рёбра графа не меняются — перед записью и после неё
  сверяются количество нод/рёбер, порядок id и сами рёбра; при расхождении
  транзакция откатывается;
* непустые значения слотов, которые не являются строками, не теряются:
  остаются в ``promptSlots`` и считаются «остатком» (residual).

Запуск (на остановленном сервере, после бэкапа):

    .venv\\Scripts\\python.exe scripts\\migrate_prompt_slots.py --db data\\state.db
    .venv\\Scripts\\python.exe scripts\\migrate_prompt_slots.py --db data\\state.db --apply
"""

from __future__ import annotations

import argparse
import copy
import json
import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

LEGACY_KEY = "promptSlots"
CANON_KEY = "prompt_slot_variants"
DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "state.db"


class MigrationAbort(RuntimeError):
    """Проверка целостности не прошла — писать нельзя."""


@dataclass
class ProjectPlan:
    project_id: int
    title: str
    nodes_before: int = 0
    edges_before: int = 0
    nodes_after: int = 0
    edges_after: int = 0
    canon_keys_before: int = 0
    canon_keys_after: int = 0
    legacy_nodes_before: int = 0
    cleaned_nodes: int = 0
    added_keys: int = 0
    added_slots: int = 0
    main_slots: int = 0
    extra_slots: int = 0
    style_slots: int = 0
    conflicts: list[str] = field(default_factory=list)
    residual_nodes: list[str] = field(default_factory=list)
    new_meta: dict[str, Any] | None = None
    changed: bool = False


def _clean_slots(raw: Any) -> tuple[dict[str, str], dict[str, Any]]:
    """Валидные строковые слоты и «остаток» (непустые нестроковые значения)."""
    if not isinstance(raw, dict):
        return {}, {}
    valid: dict[str, str] = {}
    residual: dict[str, Any] = {}
    for slot, value in raw.items():
        key = str(slot or "").strip()
        if not key:
            continue
        if isinstance(value, str):
            if value.strip():
                valid[key] = value.strip()
        elif value is not None:
            residual[key] = value
    return valid, residual


def _meta_dict(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (bytes, str)):
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        if not text.strip() or text.strip() == "null":
            return None
        value = json.loads(text)
        return value if isinstance(value, dict) else None
    return None


def _graph_of(meta: dict[str, Any]) -> dict[str, Any] | None:
    graph = meta.get("canvas_graph")
    return graph if isinstance(graph, dict) else None


def _graph_shape(graph: dict[str, Any]) -> tuple[list[str], int, list[Any]]:
    """(id нод по порядку, число рёбер, рёбра как есть) — для сверки состава."""
    nodes = graph.get("nodes") if isinstance(graph.get("nodes"), list) else []
    edges = graph.get("edges") if isinstance(graph.get("edges"), list) else []
    ids = [str(n.get("id")) for n in nodes if isinstance(n, dict)]
    return ids, len(edges), edges


def plan_project(project_id: int, title: str, meta: dict[str, Any]) -> ProjectPlan:
    """Посчитать изменения проекта, не трогая исходный meta."""
    plan = ProjectPlan(project_id=project_id, title=title)
    graph = _graph_of(meta)
    if graph is None:
        plan.new_meta = meta
        return plan

    ids_before, edges_before, edges_list_before = _graph_shape(graph)
    plan.nodes_before = len(ids_before)
    plan.edges_before = edges_before
    nodes = graph.get("nodes") if isinstance(graph.get("nodes"), list) else []

    new_meta = copy.deepcopy(meta)
    new_graph = _graph_of(new_meta)
    assert new_graph is not None
    new_nodes = new_graph.get("nodes") if isinstance(new_graph.get("nodes"), list) else []

    variants_raw = new_meta.get(CANON_KEY)
    if variants_raw is not None and not isinstance(variants_raw, dict):
        raise MigrationAbort(
            f"проект #{project_id}: {CANON_KEY} имеет тип {type(variants_raw).__name__}, ожидался объект"
        )
    variants: dict[str, Any] = dict(variants_raw) if isinstance(variants_raw, dict) else {}
    plan.canon_keys_before = len(variants)

    for node in new_nodes:
        if not isinstance(node, dict):
            continue
        data = node.get("data")
        if not isinstance(data, dict):
            continue
        config = data.get("config")
        if not isinstance(config, dict) or LEGACY_KEY not in config:
            continue
        plan.legacy_nodes_before += 1
        node_id = str(node.get("id"))
        legacy_raw = config.get(LEGACY_KEY)
        valid, residual = _clean_slots(legacy_raw)
        if not isinstance(legacy_raw, dict):
            # promptSlots не объект: не рискуем, оставляем как есть.
            plan.residual_nodes.append(node_id)
            continue

        existing = variants.get(node_id)
        if existing is not None and not isinstance(existing, dict):
            raise MigrationAbort(
                f"проект #{project_id}, узел {node_id}: {CANON_KEY}[{node_id!r}] "
                f"имеет тип {type(existing).__name__}, ожидался объект"
            )
        merged: dict[str, Any] = dict(existing or {})
        was_key = node_id in variants
        for slot, value in valid.items():
            if slot in merged and merged[slot] != value:
                plan.conflicts.append(f"{node_id}.{slot}: канон={merged[slot]!r} → config={value!r}")
            if merged.get(slot) != value:
                plan.added_slots += 1
                if slot == "main":
                    plan.main_slots += 1
                else:
                    plan.extra_slots += 1
                    if slot == "style":
                        plan.style_slots += 1
            merged[slot] = value
        if merged:
            variants[node_id] = merged
            if not was_key:
                plan.added_keys += 1

        # Снимаем контейнер; нестроковый остаток (если был) не теряем.
        new_config = dict(config)
        new_config.pop(LEGACY_KEY, None)
        if residual:
            new_config[LEGACY_KEY] = residual
            plan.residual_nodes.append(node_id)
        if new_config:
            data["config"] = new_config
        else:
            data.pop("config", None)
        plan.cleaned_nodes += 1

    if variants:
        new_meta[CANON_KEY] = variants

    ids_after, edges_after, edges_list_after = _graph_shape(new_graph)
    plan.nodes_after = len(ids_after)
    plan.edges_after = edges_after
    plan.canon_keys_after = len(variants)
    plan.changed = bool(
        plan.cleaned_nodes or plan.added_slots or plan.added_keys or new_meta != meta
    )

    # Жёсткие инварианты: состав/порядок нод и рёбра не изменились.
    if plan.nodes_before != plan.nodes_after:
        raise MigrationAbort(
            f"проект #{project_id}: число нод {plan.nodes_before} → {plan.nodes_after}"
        )
    if plan.edges_before != plan.edges_after:
        raise MigrationAbort(
            f"проект #{project_id}: число рёбер {plan.edges_before} → {plan.edges_after}"
        )
    if ids_before != ids_after:
        raise MigrationAbort(f"проект #{project_id}: изменился состав/порядок id нод")
    if edges_list_before != edges_list_after:
        raise MigrationAbort(f"проект #{project_id}: изменились рёбра графа")

    plan.new_meta = new_meta
    return plan


def _open(db_path: Path, *, write: bool, timeout: float = 10.0) -> sqlite3.Connection:
    if write:
        conn = sqlite3.connect(db_path.as_posix(), timeout=timeout)
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.isolation_level = None
        return conn
    uri = f"file:{db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=timeout)
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


def _load_projects(conn: sqlite3.Connection) -> list[tuple[int, str, dict[str, Any]]]:
    rows = conn.execute("SELECT id, title, meta FROM projects ORDER BY id").fetchall()
    out: list[tuple[int, str, dict[str, Any]]] = []
    for project_id, title, meta_raw in rows:
        meta = _meta_dict(meta_raw)
        if meta is None:
            continue
        out.append((int(project_id), str(title or ""), meta))
    return out


def _line(plan: ProjectPlan) -> str:
    parts = [
        f"ноды {plan.nodes_before}→{plan.nodes_after}",
        f"рёбра {plan.edges_before}→{plan.edges_after}",
        f"канон-ключей {plan.canon_keys_before}→{plan.canon_keys_after}",
        f"легаси-нод {plan.legacy_nodes_before}→"
        f"{plan.legacy_nodes_before - plan.cleaned_nodes if not plan.residual_nodes else '?'}",
        f"снято контейнеров {plan.cleaned_nodes}",
        f"добавлено ключей {plan.added_keys}, слотов {plan.added_slots} "
        f"(main={plan.main_slots}, доп.={plan.extra_slots}, style={plan.style_slots})",
        f"конфликтов {len(plan.conflicts)}",
    ]
    return ", ".join(parts)


def _check_no_legacy(conn: sqlite3.Connection, plans: list[ProjectPlan]) -> None:
    """После записи: ноды/рёбра те же, legacy-контейнеров без остатка нет."""
    for plan in plans:
        if not plan.changed:
            continue
        row = conn.execute("SELECT meta FROM projects WHERE id = ?", (plan.project_id,)).fetchone()
        meta = _meta_dict(row[0] if row else None)
        if meta is None:
            raise MigrationAbort(f"проект #{plan.project_id}: meta пропала после записи")
        graph = _graph_of(meta)
        if graph is None:
            raise MigrationAbort(f"проект #{plan.project_id}: canvas_graph пропал после записи")
        ids, edges_count, edges = _graph_shape(graph)
        if len(ids) != plan.nodes_before or edges_count != plan.edges_before:
            raise MigrationAbort(
                f"проект #{plan.project_id}: после записи ноды/рёбра "
                f"{len(ids)}/{edges_count} вместо {plan.nodes_before}/{plan.edges_before}"
            )
        for node in graph.get("nodes") or []:
            data = node.get("data") if isinstance(node, dict) and isinstance(node.get("data"), dict) else {}
            config = data.get("config") if isinstance(data.get("config"), dict) else {}
            nid = str(node.get("id")) if isinstance(node, dict) else ""
            if LEGACY_KEY in config and nid not in plan.residual_nodes:
                raise MigrationAbort(
                    f"проект #{plan.project_id}, узел {nid}: promptSlots остался после записи"
                )


def run(db_path: Path, *, apply: bool) -> int:
    if not db_path.is_file():
        print(f"ОШИБКА: БД не найдена: {db_path}", file=sys.stderr)
        return 2

    mode_label = "APPLY (запись)" if apply else "DRY-RUN (только чтение, без записи)"
    print(f"Режим: {mode_label}")
    print(f"БД: {db_path}")
    print(f"Правило: config.promptSlots → meta.{CANON_KEY}; при конфликте побеждает config; "
          f"отсутствующие в legacy ключи канона сохраняются")

    conn = _open(db_path, write=apply)
    try:
        if apply:
            conn.execute("BEGIN IMMEDIATE")
        projects = _load_projects(conn)
        plans: list[ProjectPlan] = []
        changed_plans: list[ProjectPlan] = []

        for project_id, title, meta in projects:
            try:
                plan = plan_project(project_id, title, meta)
            except MigrationAbort as e:
                print(f"ОШИБКА: {e}", file=sys.stderr)
                print("Миграция ОСТАНОВЛЕНА, ничего не записано.", file=sys.stderr)
                if apply:
                    conn.execute("ROLLBACK")
                return 1
            plans.append(plan)
            if plan.changed:
                changed_plans.append(plan)
                print(f"#{plan.project_id} «{title}»: {_line(plan)}")
                for conflict in plan.conflicts:
                    print(f"    конфликт: {conflict}")
                if plan.residual_nodes:
                    print(f"    ВНИМАНИЕ: нестроковые/битые слоты оставлены в config: "
                          f"{', '.join(plan.residual_nodes)}")

        totals = {
            "projects": len(plans),
            "changed": len(changed_plans),
            "nodes_before": sum(p.nodes_before for p in plans),
            "nodes_after": sum(p.nodes_after for p in plans),
            "edges_before": sum(p.edges_before for p in plans),
            "edges_after": sum(p.edges_after for p in plans),
            "legacy_nodes": sum(p.legacy_nodes_before for p in plans),
            "cleaned_nodes": sum(p.cleaned_nodes for p in plans),
            "canon_before": sum(p.canon_keys_before for p in plans),
            "canon_after": sum(p.canon_keys_after for p in plans),
            "added_keys": sum(p.added_keys for p in plans),
            "added_slots": sum(p.added_slots for p in plans),
            "main_slots": sum(p.main_slots for p in plans),
            "extra_slots": sum(p.extra_slots for p in plans),
            "style_slots": sum(p.style_slots for p in plans),
            "conflicts": sum(len(p.conflicts) for p in plans),
            "residual_nodes": sum(len(p.residual_nodes) for p in plans),
        }
        print(
            "ИТОГО: "
            f"проектов {totals['projects']}, изменить {totals['changed']}; "
            f"ноды {totals['nodes_before']}→{totals['nodes_after']}, "
            f"рёбра {totals['edges_before']}→{totals['edges_after']}; "
            f"канон-ключей {totals['canon_before']}→{totals['canon_after']}; "
            f"легаси-нод {totals['legacy_nodes']}, снято {totals['cleaned_nodes']}; "
            f"добавлено ключей {totals['added_keys']}, слотов {totals['added_slots']} "
            f"(main={totals['main_slots']}, доп.={totals['extra_slots']}, style={totals['style_slots']}); "
            f"конфликтов {totals['conflicts']}, остатков {totals['residual_nodes']}"
        )

        if not changed_plans:
            print("Изменений нет — применять нечего.")
            if apply:
                conn.execute("ROLLBACK")
            return 0

        if not apply:
            print("DRY-RUN: БД не изменена. Для применения выполните ту же команду с --apply "
                  "на остановленном сервере (после бэкапа).")
            return 0

        for plan in changed_plans:
            payload = json.dumps(plan.new_meta, ensure_ascii=False, separators=(",", ":"))
            cur = conn.execute(
                "UPDATE projects SET meta = ? WHERE id = ?",
                (payload, plan.project_id),
            )
            if cur.rowcount != 1:
                raise MigrationAbort(
                    f"проект #{plan.project_id}: UPDATE затронул {cur.rowcount} строк"
                )
        _check_no_legacy(conn, changed_plans)
        conn.execute("COMMIT")
        print(f"APPLY: обновлено проектов {len(changed_plans)}, legacy-контейнеров снято "
              f"{totals['cleaned_nodes']}. БД записана.")
        return 0
    except MigrationAbort as e:
        print(f"ОШИБКА: {e}", file=sys.stderr)
        print("Миграция ОТМЕНЕНА (rollback), БД не изменена.", file=sys.stderr)
        try:
            if apply:
                conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        return 1
    except sqlite3.Error as e:
        print(f"ОШИБКА SQLite: {e}", file=sys.stderr)
        try:
            if apply:
                conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        return 1
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001 — только для консоли Windows
        pass
    parser = argparse.ArgumentParser(
        description="Перенос config.promptSlots в канон meta.prompt_slot_variants (dry-run по умолчанию)."
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"путь к SQLite БД (по умолчанию {DEFAULT_DB})")
    parser.add_argument("--apply", action="store_true", help="записать изменения (без флага — dry-run)")
    args = parser.parse_args(argv)
    return run(args.db.resolve(), apply=args.apply)


if __name__ == "__main__":
    raise SystemExit(main())
