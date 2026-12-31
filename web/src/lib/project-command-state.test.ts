import { strict as assert } from "node:assert";
import { test } from "node:test";
import { getProjectCommand, runProjectCommand, subscribeProjectCommands } from "./project-command-state.ts";

function deferred() {
  let resolve!: () => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<void>((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

test("start feedback precedes delayed preparation and deduplicates until confirmation", async () => {
  const prepare = deferred();
  const request = deferred();
  const confirm = deferred();
  const states: unknown[] = [];
  const unsubscribe = subscribeProjectCommands(() => states.push(getProjectCommand(101)));
  let sends = 0;
  const work = runProjectCommand(101, { kind: "start", nodeKey: "gpt_a" }, async () => {
    assert.deepEqual(getProjectCommand(101), { kind: "start", nodeKey: "gpt_a" });
    await prepare.promise;
    sends++;
    await request.promise;
    await confirm.promise;
  });
  assert.deepEqual(states, [{ kind: "start", nodeKey: "gpt_a" }]);
  assert.equal(sends, 0);
  await runProjectCommand(101, { kind: "start", nodeKey: "gpt_a" }, async () => { sends++; });
  assert.equal(sends, 0);
  prepare.resolve();
  await Promise.resolve();
  assert.equal(sends, 1);
  request.resolve();
  await Promise.resolve();
  assert.deepEqual(getProjectCommand(101), { kind: "start", nodeKey: "gpt_a" });
  confirm.resolve();
  await work;
  assert.equal(getProjectCommand(101), null);
  assert.equal(states.length, 2);
  unsubscribe();
});

test("stop feedback is shared project-wide; delayed failure releases for retry", async () => {
  const request = deferred();
  let sends = 0;
  const work = runProjectCommand(102, { kind: "stop" }, async () => { sends++; await request.promise; });
  assert.deepEqual(getProjectCommand(102), { kind: "stop" });
  await runProjectCommand(102, { kind: "stop" }, async () => { sends++; });
  assert.equal(sends, 1);
  const failure = assert.rejects(work, /mock failure/);
  request.reject(new Error("mock failure"));
  await failure;
  assert.equal(getProjectCommand(102), null);
  await runProjectCommand(102, { kind: "stop" }, async () => { sends++; });
  assert.equal(sends, 2);
});

test("start errors release immediately and projects keep independent locks", async () => {
  const request = deferred();
  const work = runProjectCommand(103, { kind: "start", nodeKey: "a" }, () => request.promise);
  await runProjectCommand(104, { kind: "start", nodeKey: "b" }, async () => {});
  assert.equal(getProjectCommand(104), null);
  assert.deepEqual(getProjectCommand(103), { kind: "start", nodeKey: "a" });
  const failure = assert.rejects(work, /failed start/);
  request.reject(new Error("failed start"));
  await failure;
  let retried = false;
  await runProjectCommand(103, { kind: "start", nodeKey: "a" }, async () => { retried = true; });
  assert.equal(retried, true);
});

test("stop supersedes delayed start preparation immediately and prevents late run", async () => {
  const prepare = deferred();
  const stopping = deferred();
  let starts = 0;
  let stops = 0;
  const start = runProjectCommand(105, { kind: "start", nodeKey: "a" }, async (isCurrent) => {
    await prepare.promise;
    if (!isCurrent()) return;
    starts++;
  });
  const stop = runProjectCommand(105, { kind: "stop" }, async () => { stops++; await stopping.promise; });
  assert.deepEqual(getProjectCommand(105), { kind: "stop" });
  await runProjectCommand(105, { kind: "stop" }, async () => { stops++; });
  prepare.resolve();
  await start;
  await Promise.resolve();
  assert.equal(starts, 0);
  assert.equal(stops, 1);
  assert.deepEqual(getProjectCommand(105), { kind: "stop" });
  stopping.resolve();
  await stop;
  assert.equal(getProjectCommand(105), null);
});

test("stop waits for submitted start before sending and retains its own lock", async () => {
  const submitted = deferred();
  const stopping = deferred();
  const order: string[] = [];
  const start = runProjectCommand(106, { kind: "start", nodeKey: "a" }, async () => {
    order.push("start");
    await submitted.promise;
    order.push("started");
  });
  const stop = runProjectCommand(106, { kind: "stop" }, async () => {
    order.push("stop");
    await stopping.promise;
  });
  assert.deepEqual(order, ["start"]);
  assert.deepEqual(getProjectCommand(106), { kind: "stop" });
  submitted.resolve();
  await start;
  await Promise.resolve();
  assert.deepEqual(order, ["start", "started", "stop"]);
  assert.deepEqual(getProjectCommand(106), { kind: "stop" });
  stopping.resolve();
  await stop;
});
