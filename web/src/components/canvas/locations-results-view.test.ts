import assert from "node:assert/strict";
import { test } from "node:test";
import { readFileSync } from "node:fs";
const source = readFileSync(new URL("./locations-results-view.tsx", import.meta.url), "utf8");

test("locations mirrors actual Hero card layout with uncropped full image", () => {
  assert.match(source, /grid grid-cols-2 gap-3/);
  assert.match(source, /rounded-xl border border-white\/10 bg-black\/25 p-2/);
  assert.match(source, /block h-auto w-full object-contain/);
  assert.match(source, /aspectRatio: "16 \/ 9"/);
  assert.match(source, /absolute right-1\.5 top-1\.5/);
  assert.doesNotMatch(source, /MediaGalleryCard|MediaGalleryGrid|max-h-48/);
  assert.match(source, /Характеристики локации/);
  assert.match(source, /openCard === item\.code/);
});
test("Hero-style zoom stays read-only, closes and supports native file actions", () => {
  assert.match(source, /z-\[300\]/);
  assert.match(source, /max-h-\[88vh\] max-w-\[92vw\]/);
  assert.match(source, /event\.key === "Escape"/);
  assert.match(source, /target="_blank"/);
  assert.match(source, /download/);
  assert.match(source, /event\.stopPropagation/);
  assert.doesNotMatch(source, /patchFrame|api\.run|runProjectStep/);
  assert.match(source, /regenerate\.mutate\(item\.code\)/);
  assert.match(source, /upload\.mutate\(\{ code: item\.code, file \}\)/);
  assert.match(source, /remove\.mutate\(item\.code\)/);
  assert.match(source, /window\.confirm/);
  assert.match(source, /add\.mutate\(\)/);
  assert.match(source, /saveLocation\(projectId, item\.code, fields\)/);
  assert.match(source, /item\.editable \?\?/);
  assert.match(source, /type="file" accept="image\/png,image\/jpeg,image\/webp"/);
});
test("layout keeps polling, per-item errors and truthful selected count", () => {
  assert.match(source, /refetchInterval: 5000/);
  assert.match(source, /refetchIntervalInBackground: true/);
  assert.match(source, /locationsSelectedReady\(query\.data\)/);
  assert.match(source, /item\.error \|\| item\.progress\?\.error/);
  assert.match(source, /locationStateLabel\(item\)/);
  assert.match(source, /старое превью/);
  assert.match(source, /Промт изображения/);
  assert.match(source, /Промт следующего запуска/);
  assert.doesNotMatch(source, /query\.data\?\.ready \?\? 0/);
});
