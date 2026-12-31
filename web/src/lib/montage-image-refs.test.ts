import assert from "node:assert/strict";
import { test } from "node:test";
import { attachedRefCount, refsForImage } from "./montage-image-refs.ts";
import type { MontageBoardUsedRef, MontageManualRef } from "./types.ts";

const file = (path: string, version = 1) => `/api/files?path=${encodeURIComponent(path)}&v=${version}`;
const ref = (key: string, extra: Partial<MontageBoardUsedRef> = {}): MontageBoardUsedRef => ({
  key, kind: "character", code: key.split(":")[1], name: "same name", image_url: file(key), ...extra,
});

test("START and END show only their own references and Image ordering", () => {
  const refs = [
    ref("previous:end", { phases: ["end"], end_index: 2 }),
    ref("character:c01", { phases: ["start", "end"], start_index: 2, end_index: 1 }),
    ref("location:f01", { phases: ["start"], start_index: 1 }),
  ];
  assert.deepEqual(refsForImage(refs, "start").map(r => r.key), ["location:f01", "character:c01"]);
  assert.deepEqual(refsForImage(refs, "end").map(r => [r.key, r.image_index]), [["character:c01", 1], ["previous:end", 2]]);
});

test("count excludes hidden and missing files and deduplicates manual by file, not name", () => {
  const used = [ref("character:c01"), ref("character:c02"), ref("character:c010"), ref("missing:x", { image_url: null })];
  const manual: MontageManualRef[] = [
    { id: "1", kind: "character", kind_label: "character", name: "renamed", image_url: file("character:c02", 9) },
    { id: "2", kind: "other", kind_label: "other", name: "same name", image_url: file("another-file") },
  ];
  assert.equal(attachedRefCount(used, manual, new Set(["c01"])), 3);
  assert.equal(attachedRefCount([], [], new Set()), 0);
});
