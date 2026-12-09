import assert from "node:assert/strict";
import test from "node:test";

import { mediaOptionsForModel } from "./node-media-options.ts";

test("Sunburst exposes quality separately from resolution and preserves16:9", () => {
  const options = mediaOptionsForModel("gpt-image-2.6-sunburst");
  assert.ok(options);
  assert.deepEqual(options.resolutions, ["1K", "2K"]);
  assert.deepEqual(options.qualities.map((quality) => quality.id), ["low", "medium", "high"]);
  assert.ok(options.aspects.includes("16:9"));
  assert.equal(options.defaultResolution, "2K");
  assert.equal(options.defaultQuality, "medium");
  assert.equal(options.defaultAspect, "16:9");
});

test("GPT Image2 does not offer unsupported4K that the backend would replace", () => {
  assert.deepEqual(mediaOptionsForModel("gpt-image-2")?.resolutions, ["1K", "2K"]);
});
