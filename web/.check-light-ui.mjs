import { chromium } from "playwright";

const browser = await chromium.launch({ channel: "chrome", headless: true });
const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
await context.addInitScript(() => {
  localStorage.setItem("vp-studio-selected-project-id", "7");
  localStorage.setItem("vp-studio-sidebar-collapsed", "true");
});
const page = await context.newPage();
const errors = [];
page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
await page.goto("http://127.0.0.1:8765/", { waitUntil: "domcontentloaded", timeout: 60000 });
await page.waitForTimeout(9000);
const card = page.locator(".react-flow__node").filter({ hasText: "Локации со светом" }).first();
const buttons = await card.locator("button").evaluateAll((els) => els.map((b) => ({ text: (b.textContent || "").trim(), title: b.getAttribute("title") || "" })));
console.log("card buttons", JSON.stringify(buttons, null, 2));
const viewButton = card.getByText("Полный просмотр", { exact: false }).first();
try {
  await viewButton.click({ timeout: 5000 });
} catch (e) {
  console.log("normal click failed", String(e).slice(0, 200));
  await card.getByText("Полный просмотр", { exact: false }).first().evaluate((el) => el.click());
}
await page.waitForTimeout(2000);
const dialog = await page.evaluate(() => {
  const dlg = document.querySelector('[role="dialog"]');
  if (!dlg) return { found: false };
  const imgs = Array.from(dlg.querySelectorAll("img")).map((i) => i.getAttribute("src") || "");
  return {
    found: true,
    text: (dlg.textContent || "").replace(/\s+/g, " ").slice(0, 1000),
    imgs: imgs.length,
    lightImgs: imgs.filter((s) => s.includes("light_nodes")).length,
  };
});
console.log("dialog", JSON.stringify(dialog, null, 2));
console.log("console errors:", errors.slice(0, 10));
await browser.close();
