import { expect, test } from "@playwright/test";

// Q&A-Antworten sind Modellausgabe: Markdown wird als DOM-Knoten aufgebaut, HTML darin bleibt Text.
test("markdown table in an answer renders as a table; model HTML stays text", async ({ page }) => {
  await page.goto("/");
  await page.waitForFunction(() => /^ses-/.test(document.querySelector("#sessionId")?.textContent || ""));
  await page.evaluate(() => addBubble("agent", [
    "Vergleich:", "", "| Produkt | Risikoklasse |", "|---|:---:|",
    "| **Nachhaltigkeitsfonds A** | B (R-01) |", "| <img src=x onerror=window.pwned=1> | C |", "",
    "Fazit: beide geeignet."].join("\n")));
  const bubble = page.locator(".bubble.agent").last();
  await expect(bubble.locator("table.md-table th")).toHaveText(["Produkt", "Risikoklasse"]);
  await expect(bubble.locator("table.md-table tbody tr")).toHaveCount(2);
  await expect(bubble.locator("tbody strong")).toHaveText("Nachhaltigkeitsfonds A");
  await expect(bubble.locator("img")).toHaveCount(0);
  await expect(bubble).toContainText("<img src=x onerror=window.pwned=1>");
  await expect(bubble).toContainText("Fazit: beide geeignet.");
  await expect(bubble).not.toContainText("|---");
  expect(await page.evaluate(() => window.pwned)).toBeUndefined();
});
