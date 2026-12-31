import assert from "node:assert/strict";
import test from "node:test";
import {
  patchCurrentStepRunning,
  patchNodeRunStarted,
  patchNodeRunsStopped,
} from "./project-run-cache.ts";
import { applyNodeRunProgress } from "./node-run-progress.ts";
import type { NodeRunDTO, WorkflowRunDetail } from "./types";

const OLD = "2026-12-24T10:05:00";
const NOW = "2026-12-25T09:00:00Z";

const node = (patch: Partial<NodeRunDTO> = {}): NodeRunDTO =>
  ({
    id: 1,
    workflow_run_id: 7,
    node_key: "n_images_2",
    node_type: "images",
    status: "done",
    progress: 100,
    progress_text: "Готово",
    error: null,
    hitl_request_id: null,
    attempts: 2,
    started_at: "2026-12-24T10:00:00",
    finished_at: OLD,
    updated_at: OLD,
    meta: { unit_progress: { done: 10, total: 10 } },
    ...patch,
  }) as NodeRunDTO;

const run = (
  nodes: NodeRunDTO[] = [node()],
  patch: Partial<WorkflowRunDetail> = {},
): WorkflowRunDetail =>
  ({
    id: 7,
    workflow_id: 1,
    project_id: 7,
    status: "paused",
    started_at: null,
    finished_at: null,
    created_at: OLD,
    updated_at: OLD,
    nodes_snapshot: [],
    edges_snapshot: [],
    node_runs: nodes,
    ...patch,
  }) as WorkflowRunDetail;

const runtimeOf = (n: NodeRunDTO) => ({
  status: n.status,
  progress: n.progress,
  progressTracked: n.meta?.unit_progress != null,
  progressText: n.progress_text,
  error: n.error,
  attempts: n.attempts,
  startedAt: n.started_at,
  finishedAt: n.finished_at,
  progressRunId: 7,
  progressUpdatedAt: n.updated_at,
});

test("start marks only the clicked node running immediately", () => {
  const before = run([node(), node({ id: 2, node_key: "n_other", status: "done" })]);
  const after = patchNodeRunStarted(before, "n_images_2", NOW);
  const clicked = after.node_runs[0];
  assert.equal(clicked.status, "running");
  assert.equal(clicked.attempts, 2);
  assert.equal(clicked.progress, 0);
  assert.equal(clicked.progress_text, null);
  assert.equal(clicked.finished_at, null);
  assert.equal(after.node_runs[1], before.node_runs[1]);
  assert.equal(after.status, "running");
});

test("optimistic start time is now, not the node's stale updated_at", () => {
  const before = run([
    node({
      status: "done",
      attempts: 2,
      started_at: "2026-12-24T10:00:00",
      finished_at: OLD,
      updated_at: OLD,
    }),
  ]);
  const after = patchNodeRunStarted(before, "n_images_2", NOW);
  const clicked = after.node_runs[0];
  assert.equal(clicked.started_at, "2026-12-25T09:00:00.000");
  assert.equal(clicked.updated_at, "2026-12-24T10:05:00.001");
  assert.notEqual(clicked.started_at, clicked.updated_at);
});

test("optimistic stamp does not leapfrog the next real server row", () => {
  // Wall-clock here would be 2026-12-25T09:00, i.e. after the server row
  // 2026-12-24T10:06 — and the stale-poll guard would throw that row away.
  const before = run([node({ status: "pending", attempts: 0, started_at: null, finished_at: null, progress: 0, progress_text: null })]);
  const optimistic = patchNodeRunStarted(before, "n_images_2", NOW);
  const first = optimistic.node_runs[0];
  assert.equal(first.updated_at, "2026-12-24T10:05:00.001");
  const server = {
    ...first,
    status: "running" as const,
    progress: 40,
    progress_text: "40/100",
    updated_at: "2026-12-24T10:06:00.000000",
  };
  const visual = applyNodeRunProgress(runtimeOf(first), server, 7);
  assert.equal(visual.progress, 40);
  assert.equal(visual.progressText, "40/100");
});

test("server progress reaches UI after optimistic start (server keeps attempts=0)", () => {
  const before = run([
    node({
      status: "pending",
      attempts: 0,
      started_at: null,
      finished_at: null,
      progress: 0,
      progress_text: null,
    }),
  ]);
  const optimistic = patchNodeRunStarted(before, "n_images_2", NOW);
  const started = optimistic.node_runs[0];
  assert.equal(started.attempts, 0);
  const server = {
    ...started,
    status: "running" as const,
    attempts: 0,
    progress: 40,
    progress_text: "40/100",
    // Сервер стартовал чуть раньше клиента; attempts он не увеличивает.
    started_at: "2026-12-25T08:59:59.900",
    updated_at: "2026-12-25T08:59:59.900000",
  };
  const visual = applyNodeRunProgress(runtimeOf(started), server, 7);
  assert.equal(visual.status, "running");
  assert.equal(visual.progress, 40);
  assert.equal(visual.progressText, "40/100");
  assert.equal(visual.attempts, 0);
});

test("optimistic start passes the stale-poll guard (spinner is visible)", () => {
  const before = run([node({ status: "done", attempts: 2 })]);
  const after = patchNodeRunStarted(before, "n_images_2", NOW);
  const visual = applyNodeRunProgress(runtimeOf(before.node_runs[0]), after.node_runs[0], 7);
  assert.equal(visual.status, "running");
  assert.equal(visual.attempts, 2);
  assert.equal(visual.progress, 0);
});

test("start for a node without a NodeRun is a no-op, not a crash", () => {
  const before = run();
  assert.equal(patchNodeRunStarted(before, "n_unknown", NOW), before);
});

test("stop turns running/queued nodes pending at once and keeps accepted progress", () => {
  const before = run([
    node({ status: "running", attempts: 1, started_at: "2026-12-24T10:00:00", finished_at: null, progress: 14, progress_text: "14/524" }),
    node({ id: 2, node_key: "n_queued", status: "queued", attempts: 1, started_at: null, finished_at: null }),
    node({ id: 3, node_key: "n_done", status: "done" }),
  ]);
  const after = patchNodeRunsStopped(before, NOW);
  assert.equal(after.node_runs[0].status, "pending");
  assert.equal(after.node_runs[0].progress, 14);
  assert.equal(after.node_runs[0].attempts, 0);
  assert.equal(after.node_runs[0].started_at, null);
  assert.equal(after.node_runs[1].status, "pending");
  assert.equal(after.node_runs[2], before.node_runs[2]);
  assert.equal(after.status, "paused");
});

test("optimistic stop passes the stale-poll guard (spinner disappears)", () => {
  const before = run([node({ status: "running", attempts: 1, started_at: "2026-12-24T10:00:00", finished_at: null, progress: 14, progress_text: "14/524" })]);
  const after = patchNodeRunsStopped(before, NOW);
  const visual = applyNodeRunProgress(runtimeOf(before.node_runs[0]), after.node_runs[0], 7);
  assert.equal(visual.status, "pending");
  assert.equal(visual.progress, 14);
});

test("stop while external generation is still active keeps run status running", () => {
  const before = run([node({ status: "running", attempts: 1, started_at: "2026-12-24T10:00:00", finished_at: null })]);
  const after = patchNodeRunsStopped(before, NOW, true);
  assert.equal(after.status, "running");
  assert.equal(after.node_runs[0].status, "pending");
});

test("continue lights the linear media node for the new project status", () => {
  const before = run([
    node({ node_key: "n_images_2", node_type: "images", status: "pending", attempts: 0, started_at: null, finished_at: null }),
    node({ id: 2, node_key: "n_excel_gpt", node_type: "excel_gpt", status: "pending", attempts: 0, started_at: null, finished_at: null }),
  ]);
  const after = patchCurrentStepRunning(before, "generating_images", NOW);
  assert.equal(after.node_runs[0].status, "running");
  assert.equal(after.node_runs[1].status, "pending");
  assert.equal(after.status, "running");
});
