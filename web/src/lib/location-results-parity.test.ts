import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import path from "node:path";

const source = fs.readFileSync(path.join(process.cwd(), "src/components/canvas/node-result-views.tsx"), "utf8");
const locations = source.slice(source.indexOf("function LocationsResultsView("), source.indexOf("function BackgroundsResultsView("));
const api = fs.readFileSync(path.join(process.cwd(), "src/lib/api.ts"), "utf8");

test("Locations uses the existing results gallery controls without a new endpoint or fabricated prompt", () => {
  assert.match(locations, /createPortal/);
  assert.match(locations, /setZoom\(item\.preview_url/);
  assert.match(locations, /Промт локации/);
  assert.match(locations, /<Textarea[\s\S]*value=\{promptText\} readOnly/);
  assert.match(locations, /promptItem\?\.prompt \|\| promptItem\?\.selected_prompt/);
  assert.match(locations, /navigator\.clipboard\.writeText\(promptText\)/);
  assert.match(locations, /api\.replaceLocationImage\(projectId, file, code\)/);
  assert.match(locations, /api\.regenerateLocation\(projectId, code\)/);
  assert.match(locations, /href=\{item\.preview_url\} download/);
  assert.match(api, /locations\/\$\{encodeURIComponent\(code\)\}\/image/);
});
