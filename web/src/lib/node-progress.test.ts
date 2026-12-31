import { strict as assert } from "node:assert";
import { test } from "node:test";
import { nodeProgressPercent } from "./node-progress.ts";

test("unfinished work never rounds up to complete", () => {
  assert.equal(nodeProgressPercent("running", 99.99, true), 99);
  assert.equal(nodeProgressPercent("running", 100, true), 99);
  assert.equal(nodeProgressPercent("failed", 62.5, true), 62);
});

test("tracked zero acceptance remains zero even after node completes", () => {
  assert.equal(nodeProgressPercent("done", 0, true), 0);
  assert.equal(nodeProgressPercent("done", 75, true), 75);
  assert.equal(nodeProgressPercent("done", 100, true), 100);
  assert.equal(nodeProgressPercent("done", 0), 100);
});

test("reset and invalid values cannot leak stale progress", () => {
  for (const status of ["pending", "queued", "skipped"] as const) {
    assert.equal(nodeProgressPercent(status, 75, false), 0);
  }
  assert.equal(nodeProgressPercent("pending", 75, true), 75);
  assert.equal(nodeProgressPercent("queued", 75, true), 75);
  assert.equal(nodeProgressPercent("skipped", 75, true), 0);
  assert.equal(nodeProgressPercent("running", Number.NaN), 0);
  assert.equal(nodeProgressPercent("running", Infinity), 0);
  assert.equal(nodeProgressPercent("running", -20), 0);
});
