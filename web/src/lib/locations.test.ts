import assert from "node:assert/strict";
import { test } from "node:test";
import { readFileSync } from "node:fs";
import { isCanonicalLocationArtifact } from "./locations-contract.ts";
import { NODE_TO_STEP } from "./node-step-map.ts";
const source = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");

test("current run progress does not count stale previews as selected ready", () => {
  const contract = source("./locations.ts");
  const gallery = source("../components/canvas/locations-results-view.tsx");
  assert.match(contract, /current_settings_match === true && !item\.error/);
  assert.match(contract, /data\?\.selected_ready \?\? data\?\.items\.filter\(locationSelectedReady\)/);
  for (const state of ["queued", "running", "error"]) assert.ok(contract.includes(`state === "${state}"`));
  assert.match(gallery, /locationsSelectedReady\(query\.data\)/);
  assert.match(gallery, /locationStateLabel\(item\)/);
  assert.match(gallery, /item\.error \|\| item\.progress\?\.error/);
  assert.match(gallery, /refetchIntervalInBackground: true/);
  assert.match(gallery, /refetchOnWindowFocus: "always"/);
  assert.match(gallery, /<progress/);
  assert.doesNotMatch(gallery, /query\.data\?\.ready \?\? 0/);
});

test("locations uses its own executable loc step, not background planner", () => {
  assert.equal(NODE_TO_STEP.locations, "loc");
  assert.equal(NODE_TO_STEP.backgrounds, "bg");
});
test("canonical snapshot uses the dedicated location kind, never background sheets", () => {
  assert.equal(isCanonicalLocationArtifact({ kind: "location_reference" }), true);
  assert.equal(isCanonicalLocationArtifact({ kind: "background_reference" }), false);
  assert.equal(isCanonicalLocationArtifact({ kind: "background_image" }), false);
  assert.equal(isCanonicalLocationArtifact({ kind: "background_reference", meta: { owner_node_type: "locations", purpose: "canonical_location_topdown_sample" } }), false);
});
test("gallery keeps missing and stale-setting cards, polls its own API", () => {
  const gallery = source("../components/canvas/locations-results-view.tsx");
  assert.match(gallery, /queryKey: \["locations", projectId\]/);
  assert.match(gallery, /refetchInterval: 5000/);
  assert.match(gallery, /items\.map/);
  assert.doesNotMatch(gallery, /items.*\.filter/);
  assert.match(gallery, /current_settings_match === false/);
  assert.match(gallery, /Изображение ещё не создано/);
  assert.match(gallery, /createPortal/);
  assert.match(gallery, /download/);
  assert.match(source("./locations.ts"), /projects\/\$\{projectId\}\/locations/);
});
test("locations mirrors Hero results without frame actions", () => {
  const locations = source("../components/canvas/locations-results-view.tsx");
  const hero = source("../components/canvas/node-result-views.tsx");
  for (const gallery of [locations, hero]) {
    assert.match(gallery, /grid grid-cols-2 gap-3/);
    assert.match(gallery, /rounded-xl border border-white\/10 bg-black\/25 p-2/);
    assert.match(gallery, /block h-auto w-full object-contain/);
  }
  assert.doesNotMatch(locations, /MediaGalleryGrid|MediaGalleryCard|max-h-48/);
  assert.match(locations, /Характеристики локации/);
  assert.match(locations, /z-\[300\]/);
  assert.match(locations, /Промт изображения/);
  assert.match(locations, /Промт следующего запуска/);
  assert.doesNotMatch(locations, /patchFrame|frame_id|frameVisualHitlDecision|regenerateFrame/);
});

test("locations is an image model node and has a direct gallery route", () => {
  const models = source("./node-model-catalog.ts");
  assert.match(models, /IMAGE_NODE_TYPES = new Set\(\[[\s\S]*?"locations"/);
  assert.match(models, /MEDIA_NODE_TYPES = new Set\(\[[\s\S]*?"locations"/);
  assert.match(source("../components/canvas/node-result-views.tsx"), /nodeType === "locations"\) return <LocationsResultsView/);
  assert.match(source("./node-run-status.ts"), /locations: "generating_locations"/);
  assert.match(source("./node-run-status.ts"), /locations: "locations_ready"/);
});
