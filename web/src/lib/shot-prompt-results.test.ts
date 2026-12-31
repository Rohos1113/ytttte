import assert from "node:assert/strict";
import test from "node:test";
import { shotPromptResults } from "./shot-prompt-results.ts";

test("saved shot prompts remain complete and ordered by scene without using scene image prompts", () => {
  const full = "КАДР:\n" + "полный сохранённый текст ".repeat(300);
  const result = shotPromptResults([
    { id: 20, number: 2, attrs: { кадры: [{ id: "S2-K1", промт_картинки: full, промт_картинки_конец: "конец" }] } },
    { id: 10, number: 1, attrs: { кадры: [{ id: "S1-K1", image_prompt: { start: { prompt: "контракт старт" }, end: null } }] } },
    { id: 30, number: 3, attrs: { archived: true, кадры: [{ id: "archived", промт_картинки: "old" }] } },
  ]);
  assert.deepEqual(result.map((item) => item.id), ["S1-K1", "S2-K1"]);
  assert.equal(result[1].start, full);
  assert.equal(result[1].end, "конец");
  assert.equal(result[0].start, "контракт старт");
  assert.equal(result[0].end, "");
});

test("missing and malformed shots do not invent prompt text or hide pending shots", () => {
  assert.deepEqual(shotPromptResults([{ id: 1, number: 1, attrs: {} }]), []);
  const result = shotPromptResults([{ id: 1, number: 1, attrs: { кадры: [{ id: "S1-K1" }, null] } }]);
  assert.equal(result.length, 2);
  assert.equal(result[0].start, "");
  assert.equal(result[0].end, "");
});
