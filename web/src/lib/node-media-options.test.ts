import assert from "node:assert/strict";
import { test } from "node:test";

import { mediaOptionsForModel } from "./node-media-options.ts";

test("Seedream 5.5 keeps 3:2 for item nodes", () => {
  const media = mediaOptionsForModel("seedream-5.5");
  assert.deepEqual(media?.resolutions, ["1K", "2K"]);
  assert.ok(media?.aspects.includes("3:2"));
  assert.ok(media?.aspects.includes("9:16"));
  assert.deepEqual(media?.qualities, []);
});

test("Nano Banana 3 does not advertise unsupported 3:2", () => {
  const media = mediaOptionsForModel("gemini-nano-banana-3");
  assert.deepEqual(media?.resolutions, ["1K", "2K"]);
  assert.ok(media?.aspects.includes("9:16"));
  assert.ok(!media?.aspects.includes("3:2"));
  assert.deepEqual(media?.qualities, []);
});
