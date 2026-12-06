"""Opt-in installation in one project via the graph diff/apply API, never a reset."""

from __future__ import annotations

import argparse
import copy
import json
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

NODE_ID = "n_excel_gpt_pk_prompts_v2"
VARIANT = "image_prompts_camera_v2_ru"


def proposed_graph(graph: dict[str, Any]) -> dict[str, Any]:
    nodes = copy.deepcopy(graph["nodes"])
    edges = copy.deepcopy(graph["edges"])
    if any(node["id"] == NODE_ID for node in nodes):
        return {"nodes": nodes, "edges": edges}
    images = [node for node in nodes if node.get("type") == "images"]
    if len(images) != 1:
        raise ValueError("Нужна ровно одна нода «Картинки»")
    image = images[0]
    incoming = [edge for edge in edges if edge.get("target") == image["id"]]
    if not incoming:
        raise ValueError("У «Картинок» нет входящих зависимостей")
    original_position = copy.deepcopy(image["position"])
    descendants = {image["id"]}
    while True:
        found = {edge["target"] for edge in edges if edge["source"] in descendants}
        if found <= descendants:
            break
        descendants.update(found)
    for node in nodes:
        if node["id"] in descendants:
            node["position"]["x"] += 390
    nodes.append(
        {
            "id": NODE_ID,
            "type": "excel_gpt",
            "position": original_position,
            "data": {
                "label": "Промты картинок · камера",
                "description": (
                    "Отдельный вариант без стиля и без вызова GPT. Принятая камера → "
                    "промпты начала/конца; только видимые коды внешности; точные "
                    "лист и панель фона. Недостаточные данные блокируются, "
                    "неподдержанный split-screen явно пропускается."
                ),
                "slotOverflow": True,
                "groupId": "full-pipeline",
                "groupTitle": "Полный пайплайн: сценарий → публикация",
                "config": {
                    "promptSlots": {"main": VARIANT},
                    "excelGpt": {"transport": "code", "outputMode": "project_file"},
                },
            },
        }
    )
    for edge in incoming:
        edge["target"] = NODE_ID
    edges.append(
        {
            "id": f"e_{NODE_ID}_{image['id']}",
            "source": NODE_ID,
            "target": image["id"],
            "sourceHandle": "out",
            "targetHandle": "in",
            "label": "связь",
            "data": {"kind": "after"},
        }
    )
    return {"nodes": nodes, "edges": edges}


def request_json(url: str, data: dict[str, Any] | None = None, *, method: str = "GET") -> Any:
    raw = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None
    request = urllib.request.Request(
        url, data=raw, method=method, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=90) as response:
        return json.load(response)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8766")
    parser.add_argument("--project-id", type=int, default=4)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    endpoint = f"{args.base_url}/api/projects/{args.project_id}"
    project = request_json(endpoint)
    graph = request_json(endpoint + "/graph")
    proposal = proposed_graph(graph)
    diff = request_json(endpoint + "/graph/diff", proposal, method="POST")
    print(json.dumps({"project": project["title"], "preview": diff}, ensure_ascii=False, indent=2))
    if not args.apply:
        return
    if project.get("auto_mode") or project.get("generation_active"):
        raise RuntimeError("Проект генерируется или включён авто-режим; граф не менялся")
    if not diff["valid"] or diff["diff"].get("removed_nodes"):
        raise RuntimeError("Небезопасный диф; граф не менялся")
    # Preserve the exact previous graph before making the only live write.
    folder = Path(__file__).resolve().parents[1] / "reports" / "image-prompts-camera-v2"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    backup = folder / f"project-{args.project_id}-graph-before-{stamp}.json"
    backup.write_text(json.dumps(graph, ensure_ascii=False, indent=2), encoding="utf-8")
    current = request_json(endpoint + "/graph")
    if current["nodes"] != graph["nodes"] or current["edges"] != graph["edges"]:
        raise RuntimeError("Граф изменился после preview; повтори команду")
    applied = request_json(endpoint + "/graph", {**proposal, "reset": False}, method="PUT")
    verified = request_json(endpoint + "/graph")
    assert sum(node["id"] == NODE_ID for node in verified["nodes"]) == 1
    assert any(edge["source"] == NODE_ID for edge in verified["edges"])
    assert applied["reset_done"] is False
    print(json.dumps({"installed": NODE_ID, "reset_done": False, "backup": str(backup)}, ensure_ascii=False))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
