import { readFileSync } from "node:fs";
import assert from "node:assert/strict";
import { test } from "node:test";

const source = readFileSync(new URL("../components/canvas/node-result-views.tsx", import.meta.url), "utf8");

test("all XLSX result upload controls use node result endpoint, not input attachment", () => {
  const controls = [
    source.slice(source.indexOf("function XlsxUploadBar("), source.indexOf("function DirectorPlanView(")),
    source.slice(source.indexOf("function SplitRowView("), source.indexOf("function SplitRowView(") + 4000),
  ];
  for (const control of controls) {
    assert.match(control, /nodeTables\.uploadTable\(projectId, nodeKey, undefined, file\)/);
    assert.doesNotMatch(control, /uploadExcelGptFile|inputSource:\s*"upload"/);
    for (const key of ["project", "frames", "node-tables", "node-llm-docs", "node-llm-doc", "gpt-operator-resolve", "xlsx-preview"]) {
      assert.ok(control.includes(`"${key}"`), `missing cache invalidation ${key}`);
    }
  }
});
