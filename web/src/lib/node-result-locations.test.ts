import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const source = readFileSync(new URL("../components/canvas/node-result-views.tsx", import.meta.url), "utf8");
const api = readFileSync(new URL("./api.ts", import.meta.url), "utf8");
const resolver = readFileSync(new URL("./node-result-resolver.ts", import.meta.url), "utf8");

test("locations selects an interactive gallery instead of generic assets", () => {
  assert.match(source, /nodeType === "locations"[\s\S]{0,100}LocationsResultsView/);
  const gallery = source.slice(source.indexOf("function LocationsResultsView("), source.indexOf("function BackgroundsResultsView("));
  for (const expected of [
    "api.listLocations(projectId)",
    "api.regenerateLocation(projectId, code)",
    "api.replaceLocationImage(projectId, file, code)",
    "api.generateChildLocations(projectId, childRunCodes)",
    "item.preview_url",
    "готово",
    "локаций",
    "дочерних фонов",
  ]) {
    assert.ok(gallery.includes(expected), `missing gallery interaction: ${expected}`);
  }
  assert.match(api, /projects\/\$\{projectId\}\/locations/);
  assert.match(api, /locations\/children\/run/);
  assert.match(resolver, /!isLocationReference\(a\)/);
});

test("locations shows child-background badge, parent label, tooltips and child run button", () => {
  const gallery = source.slice(source.indexOf("function LocationsResultsView("), source.indexOf("function BackgroundsResultsView("));
  for (const expected of [
    "Дочерний фон",
    "Родитель:",
    "parent_name",
    "Промт дочернего фона",
    "Перерисовать дочерний фон",
    "Загрузить PNG дочернего фона",
    "Сгенерировать дочерние фоны (",
    "blocked_reason",
    "stale_reason",
  ]) {
    assert.ok(gallery.includes(expected), `missing child-background UI: ${expected}`);
  }
  assert.match(gallery, /\{item\.child \? t\("Промт дочернего фона"\) : t\("Промт локации"\)\}/);
  assert.match(gallery, /t\("Сгенерировать дочерние фоны \(\{n\}\)", \{ n: childRunCodes\.length \}\)/);
  assert.match(gallery, /\{t\("Дочерний фон"\)\}<\/span>/);
});
