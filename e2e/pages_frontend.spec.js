import { readFile } from "node:fs/promises";
import { expect, test } from "@playwright/test";

// Deployment-Variante: Oberfläche als statische Seite auf eigener Herkunft (wie GitHub Pages, gebaut mit
// scripts/build-pages.sh), Agent Service mit Zugangscode und CORS (wie Cloud Run). Prüft Zugangsdialog, API-Aufrufe
// über die konfigurierte URL, SSE über Herkunftsgrenzen und den Download der Beratungsdokumentation.
const PAGES = "http://127.0.0.1:18840/";
const AGENT = "http://127.0.0.1:18850";
const CODE = "e2e-zugang";

test.beforeAll(async ({ request }) => {
  const r = await request.post(`${AGENT}/agent/dev/reset`, { headers: { "x-access-code": CODE } });
  expect(r.ok()).toBeTruthy();
});

test("static frontend on another origin works with the protected agent service", async ({ page }) => {
  const agentCalls = [];
  page.on("request", (r) => { if (new URL(r.url()).pathname.startsWith("/agent/")) agentCalls.push(r.url()); });
  await page.goto(PAGES);

  // Zugangscode: Dialog vor allem anderen; falscher Code bleibt im Dialog, richtiger lädt die Seite neu
  const dialog = page.locator(".access-form");
  await expect(dialog).toBeVisible();
  await expect(page.locator("#modalCard h3")).toHaveText("Zugangscode");
  await page.getByLabel("Zugangscode").fill("falsch");
  await page.getByRole("button", { name: "Weiter" }).click();
  await expect(page.locator(".access-error")).toHaveText("Der Zugangscode ist falsch.");
  await page.keyboard.press("Escape");
  await expect(dialog).toBeVisible();
  await page.getByLabel("Zugangscode").fill(CODE);
  await page.getByRole("button", { name: "Weiter" }).click();
  await expect(dialog).toBeHidden();
  await expect(page.locator("#checklist")).toContainText("Gültig");

  // Empfehlung über SSE vom Agent Service auf der anderen Herkunft
  await page.locator("#chatInput").fill("Welche Produkte passen?");
  await page.getByRole("button", { name: "Senden" }).click();
  await expect(page.locator(".fitnum")).toHaveText(["Fit 0,805", "Fit 0,530"]);
  await expect(page.locator("#runState")).not.toContainText("läuft");

  // Beratungsdokumentation: Download mit Zugangscode, Dateiname aus Content-Disposition (per CORS freigegeben)
  const download = page.waitForEvent("download");
  await page.getByRole("link", { name: "Dokumentation" }).click();
  const file = await download;
  expect(file.suggestedFilename()).toMatch(/^Beratungsdokumentation_Kunde-1024_\d{4}-\d{2}-\d{2}_ses-\w+\.html$/);
  expect(await readFile(await file.path(), "utf8")).toContain("Nachhaltigkeitsfonds A");

  // Alle API-Aufrufe gingen an den Agent Service, keiner an die Herkunft der Seite
  expect(agentCalls.length).toBeGreaterThan(5);
  expect(agentCalls.filter((url) => !url.startsWith(`${AGENT}/`))).toEqual([]);
});
