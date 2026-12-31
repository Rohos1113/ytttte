import assert from "node:assert/strict";
import { chromium } from "playwright";

// Read-only live regression: select projects in the GUI; never run a node.
const browser = await chromium.launch({ channel: "chrome", headless: true });
try {
  const page = await browser.newPage({ viewport: { width: 1800, height: 1200 } });
  await page.goto("http://127.0.0.1:8765", { waitUntil: "networkidle" });
  for (const [id, title, expectedShots, expectedEnds] of [[4, "1р", 10, 1], [5, "1 драмма", 143, null]]) {
    await page.getByText(title, { exact: true }).click();
    await page.waitForTimeout(700);
    const node = page.locator('[data-id="n_excel_gpt_pk_prompts_v2"]');
    await node.getByRole("button", { name: "Полный просмотр", exact: true }).dispatchEvent("click");
    const dialog = page.getByRole("dialog");
    await dialog.locator("[data-shot-prompt-id]").first().waitFor();
    assert.equal(await dialog.getByRole("heading").first().textContent(), "Результат — Промты картинок");
    assert.equal((await dialog.innerText()).includes("Оператор GPT ещё не запускался"), false);
    const cards = dialog.locator("[data-shot-prompt-id]");
    assert.equal(await cards.count(), expectedShots);
    const frames = await (await page.request.get(`http://127.0.0.1:8765/api/projects/${id}/frames`)).json();
    const saved = frames.filter((frame) => !frame.attrs.archived && frame.number < 1_000_000)
      .sort((a, b) => a.number - b.number).flatMap((frame) => frame.attrs["кадры"] ?? []);
    let ends = 0;
    for (let index = 0; index < saved.length; index++) {
      const shot = saved[index];
      const start = shot["промт_картинки"] || shot.image_prompt_v2?.start?.prompt || shot["промт_старт"] || "";
      const end = shot["промт_картинки_конец"] || shot.image_prompt_v2?.end?.prompt || shot["промт_конец"] || "";
      assert.equal(await cards.nth(index).getAttribute("data-shot-prompt-id"), shot.id);
      assert.equal(await cards.nth(index).locator("pre").first().textContent(), start);
      if (end) {
        ends++;
        assert.equal(await cards.nth(index).locator("pre").nth(1).textContent(), end);
      }
    }
    if (expectedEnds !== null) assert.equal(ends, expectedEnds);
    assert.equal(await dialog.locator("[data-shot-prompt-results]").isVisible(), true);
    await page.screenshot({ path: `C:/Users/Love Space/Documents/deepseek-harness/default-workspace/prompt-results-project-${id}.png`, fullPage: true });
    console.log(JSON.stringify({ project: id, shots: saved.length, ends, allSavedTextsMatch: true, correctTitle: true }));
    await dialog.getByRole("button", { name: "Закрыть", exact: true }).click();
  }
} finally {
  await browser.close();
}
