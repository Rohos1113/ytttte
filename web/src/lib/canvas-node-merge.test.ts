import assert from "node:assert/strict";
import test from "node:test";
import { mergeGraphNodesWithRuntime } from "./canvas-node-merge.ts";
import type { CanvasRuntimeData } from "./canvas-node-merge.ts";
import { applyNodeRunProgress } from "./node-run-progress.ts";
import { nodeProgressPercent } from "./node-progress.ts";
import type { NodeRunDTO } from "./types";

type RuntimeSnapshot = Parameters<typeof applyNodeRunProgress>[0];

const runtime: RuntimeSnapshot = {
  status: "pending" as const, progress: 31 / 186 * 100, progressTracked: true,
  progressText: "Принято: 31/186", error: null, attempts: 1,
  startedAt: "2026-12-11T10:00:00", finishedAt: null, progressRunId: 5,
  progressUpdatedAt: "2026-12-11T10:02:00",
};
const sourceRuntime = {
  status: "running" as const, progress: 0, progressTracked: false,
  progressText: "Old text", error: "Old error", attempts: 0,
  startedAt: "2026-12-10T10:00:00", finishedAt: "2026-12-10T10:01:00",
  progressRunId: 4, progressUpdatedAt: "2026-12-10T10:01:00",
};

function assertRuntimeSnapshot(actual: CanvasRuntimeData, expected: CanvasRuntimeData) {
  for (const key of Object.keys(expected) as (keyof CanvasRuntimeData)[]) {
    assert.equal(actual[key], expected[key], key);
  }
}

function merge(data = runtime) {
  return mergeGraphNodesWithRuntime([
    { id: "images", position: { x: 100, y: 200 }, data: sourceRuntime },
  ], [
    { id: "images", position: { x: 1, y: 2 }, selected: true, data },
  ])[0];
}

test("structure rebuild preserves the complete tracked runtime snapshot after stop", () => {
  const node = merge();
  assertRuntimeSnapshot(node.data, runtime);
  assert.deepEqual(node.position, { x: 100, y: 200 });
  assert.equal(node.selected, true);
  assert.equal(nodeProgressPercent(node.data.status, node.data.progress, node.data.progressTracked), 16);
});

test("structure rebuild preserves reset zero, false, null and missing runtime fields atomically", () => {
  const reset = { ...runtime, progress: 0, progressTracked: false, progressText: null,
    attempts: 0, startedAt: null, finishedAt: null };
  const node = mergeGraphNodesWithRuntime<CanvasRuntimeData>([
    { id: "images", position: { x: 100, y: 200 }, data: sourceRuntime },
  ], [
    { id: "images", position: { x: 1, y: 2 }, data: reset },
  ])[0];
  assertRuntimeSnapshot(node.data, reset);

  const partial = mergeGraphNodesWithRuntime<CanvasRuntimeData>([
    { id: "images", position: { x: 100, y: 200 }, data: sourceRuntime },
  ], [
    { id: "images", position: { x: 1, y: 2 }, data: { status: "pending" } },
  ])[0];
  assert.equal(partial.data.progressRunId, undefined);
  assert.equal(partial.data.progressUpdatedAt, undefined);
  assert.equal(partial.data.startedAt, undefined);
});

test("structure rebuild keeps stale-response protection for the preserved runtime", () => {
  const current = merge().data;
  const stale: NodeRunDTO = { id: 1, workflow_run_id: 5, node_type: "images",
    node_key: "images", status: "running", progress: 0, attempts: 1,
    progress_text: null, error: null, hitl_request_id: null, finished_at: null,
    started_at: runtime.startedAt ?? null, updated_at: "2026-12-11T10:01:00",
    meta: { unit_progress: { done: 0, total: 186 } },
  };
  assert.equal(applyNodeRunProgress(current, stale, 5), current);
  assert.equal(applyNodeRunProgress(current, { ...stale, updated_at: "2026-12-11T10:03:00" }, 4), current);
});

test("new nodes and previous structure without runtime use the source snapshot", () => {
  const source = { id: "images", position: { x: 100, y: 200 }, data: sourceRuntime };
  assert.equal(mergeGraphNodesWithRuntime([source], [])[0], source);
  const [node] = mergeGraphNodesWithRuntime<CanvasRuntimeData>([source], [
    { id: "images", position: { x: 1, y: 2 }, data: {} },
  ]);
  assertRuntimeSnapshot(node.data, sourceRuntime);
});
