import assert from "node:assert/strict";
import test from "node:test";
import { applyNodeRunProgress } from "./node-run-progress.ts";
import { nodeProgressPercent } from "./node-progress.ts";
import type { NodeRunDTO } from "./types";

const runtime = { status: "running" as const, progress: 25, progressTracked: true,
  progressText: "Принято: 1/4", error: null, attempts: 1,
  startedAt: "2026-12-11T10:00:00", finishedAt: null as string | null, progressRunId: 5,
  progressUpdatedAt: "2026-12-11T10:01:00" };
const dto = (patch: Partial<NodeRunDTO> = {}) => ({
  node_key: "shots", status: "running", progress: 50, progress_text: "Принято: 2/4",
  attempts: 1, started_at: runtime.startedAt, updated_at: "2026-12-11T10:02:00",
  meta: { unit_progress: { done: 2, total: 4 } }, ...patch,
} as NodeRunDTO);

test("delayed older poll cannot overwrite a newer accepted result", async () => {
  let release!: (node: NodeRunDTO) => void;
  const delayed = new Promise<NodeRunDTO>((resolve) => { release = resolve; });
  const newer = applyNodeRunProgress(runtime, dto(), 5);
  release(dto({ progress: 25, updated_at: "2026-12-11T10:01:00" }));
  assert.equal(applyNodeRunProgress(newer, await delayed, 5), newer);
  assert.equal(newer.progress, 50);
});

test("equal-timestamp pending events need a confirmed new run or attempt", () => {
  const current = applyNodeRunProgress(runtime, dto(), 5);
  assert.equal(applyNodeRunProgress(current, dto({ status: "queued", progress: 0 }), 5), current);
  assert.equal(applyNodeRunProgress(current, dto({ attempts: 0, progress: 0 }), 5), current);
  assert.equal(applyNodeRunProgress(current, dto(), 4), current);
  assert.equal(applyNodeRunProgress(current, dto({ status: "queued", attempts: 2, progress: 0 }), 5).progress, 0);
  assert.equal(applyNodeRunProgress(current, dto({ status: "pending", progress: 0 }), 6).progress, 0);
});

test("a newer authoritative explicit reset clears the previous attempt", () => {
  const current = applyNodeRunProgress(runtime, dto({ status: "done", progress: 100 }), 5);
  const reset = applyNodeRunProgress(current, dto({ status: "pending", attempts: 0,
    started_at: null, progress: 0, updated_at: "2026-12-11T10:03:00" }), 5);
  assert.equal(reset.progress, 0);
  assert.equal(reset.status, "pending");
  assert.equal(reset.attempts, 0);
});

test("canonical lower progress is displayed, never hidden by a frontend maximum", () => {
  const current = applyNodeRunProgress(runtime, dto(), 5);
  const next = applyNodeRunProgress(current, dto({ progress: 20, updated_at: "2026-12-11T10:03:00" }), 5);
  assert.equal(next.progress, 20);
  assert.equal(next.status, "running");
  assert.equal(next.progressText, "Принято: 2/4");
});

for (const status of ["pending", "queued"] as const) {
  test(`newer tracked ${status} after stop preserves accepted 31/186 and clears running`, () => {
    const progress = 31 / 186 * 100;
    const current = { ...runtime, progress, progressText: "Принято: 31/186" };
    const next = applyNodeRunProgress(current, dto({ status, progress,
      progress_text: "Принято: 31/186", finished_at: null,
      meta: { unit_progress: { done: 31, total: 186 } },
    }), 5);
    assert.equal(next.status, status);
    assert.equal(next.progress, progress);
    assert.equal(next.progressText, "Принято: 31/186");
    assert.equal(next.progressTracked, true);
    assert.equal(next.attempts, current.attempts);
    assert.equal(next.startedAt, current.startedAt);
    assert.equal(next.finishedAt, null);
    assert.equal(next.progressUpdatedAt, "2026-12-11T10:02:00");
  });

  test(`newer tracked ${status} accepts lower canonical acceptance including zero`, () => {
    const current = applyNodeRunProgress(runtime, dto(), 5);
    for (const done of [1, 0]) {
      const next = applyNodeRunProgress(current, dto({ status, progress: done / 186 * 100,
        progress_text: `Принято: ${done}/186`, updated_at: "2026-12-11T10:03:00",
        meta: { unit_progress: { done, total: 186 } },
      }), 5);
      assert.equal(next.status, status);
      assert.equal(next.progress, done / 186 * 100);
      assert.equal(next.progressTracked, true);
      assert.equal(next.progressText, `Принято: ${done}/186`);
    }
  });

  test(`tracked ${status} still rejects older runs, timestamps and attempts`, () => {
    const current = applyNodeRunProgress(runtime, dto(), 5);
    for (const updated_at of ["2026-12-11T10:01:00", current.progressUpdatedAt]) {
      assert.equal(applyNodeRunProgress(current, dto({ status, updated_at }), 5), current);
    }
    assert.equal(applyNodeRunProgress(current, dto({ status,
      updated_at: "2026-12-11T10:03:00" }), 4), current);
    assert.equal(applyNodeRunProgress(current, dto({ status, attempts: 0,
      updated_at: "2026-12-11T10:03:00" }), 5), current);
  });

  test(`newer untracked ${status} cannot clear an active attempt`, () => {
    assert.equal(applyNodeRunProgress(runtime, dto({ status, progress: 0, meta: {} }), 5), runtime);
  });
}

test("light image node progress is accepted and displayed as a percentage", () => {
  const current = {
    ...runtime,
    progress: 0,
    progressTracked: false,
    progressText: null,
    progressUpdatedAt: "2026-12-17T09:00:00",
  };
  const next = applyNodeRunProgress(
    current,
    dto({
      node_key: "n_locations_light",
      status: "running",
      progress: 53,
      progress_text: "Обработано: 8 из 15 (53%)",
      updated_at: "2026-12-17T09:00:30",
      meta: { unit_progress: { done: 8, total: 15, progress: 53 } },
    }),
    5,
  );
  assert.equal(next.progress, 53);
  assert.equal(next.progressTracked, true);
  assert.equal(next.progressText, "Обработано: 8 из 15 (53%)");
  assert.equal(nodeProgressPercent(next.status, next.progress, next.progressTracked), 53);
});

