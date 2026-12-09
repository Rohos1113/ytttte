"""Export the calibrated canvas using SQLite read-only and exact raw prompts.

Run from the repository root with its virtualenv Python. The supplied group JSON
is the geometry/model template; source execution results are never exported.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def export(source_db: Path, template: Path, output: Path, project_id: int = 4) -> dict:
    from app.services import prompt_store
    from app.services.node_group_portability import portable_group_payload

    with sqlite3.connect(source_db.resolve().as_uri() + "?mode=ro", uri=True) as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT id,tenant_id,meta,prompt_overrides,gpt_text_overrides FROM projects WHERE id=?",
            (project_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Project {project_id} does not exist")
        entries = connection.execute(
            "SELECT tenant_id,brand,project_id,step_code,name,text FROM prompt_library"
        ).fetchall()
    prompt_store._CACHE.clear()
    prompt_store._CACHE.update({(r["tenant_id"], r["brand"] or "", r["project_id"], r["step_code"], r["name"]): r["text"] for r in entries})
    prompt_store._LOADED = True
    meta = json.loads(row["meta"] or "{}")
    graph = meta["canvas_graph"]
    if len(graph["nodes"]) != 19 or len(graph["edges"]) != 16:
        raise ValueError("Source canvas changed: expected 19 nodes and 16 edges")
    raw = json.loads(template.read_text(encoding="utf-8"))
    source_nodes = {n["id"]: n for n in graph["nodes"]}
    if {n["preferred_id"] for n in raw["nodes"]} != set(source_nodes):
        raise ValueError("Template IDs do not match current source canvas")
    min_x = min(float(n["position"]["x"]) for n in graph["nodes"])
    avg_y = sum(float(n["position"]["y"]) for n in graph["nodes"]) / 19
    for node in raw["nodes"]:
        source = source_nodes[node["preferred_id"]]
        if node["dx"] != float(source["position"]["x"]) - min_x or node["dy"] != float(source["position"]["y"]) - avg_y:
            raise ValueError(f"Geometry differs for {node['preferred_id']}")
        data = source.get("data") or {}
        node["node_config"] = copy.deepcopy(data.get("config") or {})
        node["media_options"] = {key: data[key] for key in ("aspectRatio", "imageResolution", "imageQuality", "modelChannel") if key in data}
        node["node_data"] = {key: data[key] for key in ("disabled",) if key in data}
        for field, key in (("model_id", "modelId"), ("reasoning_effort", "reasoningEffort")):
            node.pop(field, None)
            if data.get(key):
                node[field] = data[key]
        operator = (meta.get("excel_gpt_nodes") or {}).get(source["id"])
        node.pop("operator_config", None)
        if isinstance(operator, dict):
            node["operator_config"] = {key: value for key, value in operator.items() if not key.startswith(("last", "uploaded")) and key not in {"gateStatus", "result", "results", "error", "status"}}
    source_edges = [(e["source"], e["target"], (e.get("data") or {}).get("kind") or "after") for e in graph["edges"]]
    if source_edges != [tuple(e) for e in raw["internal_edges"]]:
        raise ValueError("Template edges differ from source canvas")
    # Historical render receipts refer to a retired clay contract and absent node.
    # They are execution-derived metadata, not a selected portable prompt setting.
    meta.pop("render_prompt_contract", None)
    meta.pop("background_style", None)
    project = SimpleNamespace(id=row["id"], tenant_id=row["tenant_id"], meta=meta,
                              topic="", prompt_overrides=json.loads(row["prompt_overrides"] or "{}"),
                              gpt_text_overrides=json.loads(row["gpt_text_overrides"] or "{}"))
    result = portable_group_payload(project, raw)
    result["updated_at"] = datetime.now(UTC).isoformat()
    for node in result["nodes"]:
        if not node.get("operator_config"):
            node.pop("operator_config", None)
    for node in result["nodes"]:
        for asset in node.get("prompt_assets", []):
            if hashlib.sha256(asset["text"].encode("utf-8")).hexdigest() != asset["sha256"]:
                raise ValueError("Portable prompt checksum mismatch")
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"nodes": len(result["nodes"]), "edges": len(result["internal_edges"]),
                      "prompt_library_rows": len(entries), "assets": result["portability"]["prompt_assets"],
                      "checks": sorted(result["project_meta"].get("node_checks", {})),
                      "sha256": hashlib.sha256(output.read_bytes()).hexdigest()}, ensure_ascii=True))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-db", type=Path, default=ROOT / "data/state.db")
    parser.add_argument("--template", type=Path, default=ROOT / "node_groups/actual_cinema_mode.json")
    parser.add_argument("--output", type=Path, default=ROOT / "node_groups/actual_cinema_mode.json")
    parser.add_argument("--project-id", type=int, default=4)
    args = parser.parse_args()
    export(args.source_db, args.template, args.output, args.project_id)


if __name__ == "__main__":
    main()
