import { readFile } from "node:fs/promises";
import { expect, test } from "@playwright/test";

test.beforeAll(async ({ request }) => {
  const response = await request.post("http://127.0.0.1:18800/api/v1/dev/reset");
  expect(response.ok()).toBeTruthy();
});

test("advisor checks a product against a manually edited customer profile", async ({ page }) => {
  await page.goto("/");
  const checklist = page.locator("#checklist");
  const modal = page.locator("#modal");
  await expect(checklist).toContainText("Gültig");
  await expect(page.locator("#clientSelect option")).toHaveText(["Kunde 1024", "Kunde 2048"]);
  await expect(page.getByRole("button", { name: "PPT-Beispiel" })).toHaveCount(0);
  await expect(page.locator(".topbar")).not.toContainText(/Langfuse|AsyncPostgresSaver|Advisory Core/);
  const previous = await page.locator("#sessionId").textContent();
  await page.getByRole("button", { name: "Neue Sitzung" }).click();
  await expect(page.locator("#sessionId")).not.toHaveText(previous);
  await page.getByRole("button", { name: "Bearbeiten" }).click();
  await modal.getByLabel("Anlagebetrag (€)").fill("20000");
  await expect(modal.getByRole("button", { name: "Anlagebetrag übernehmen" })).toBeVisible();  // nur Betrag: keine Version
  await modal.getByLabel("Anlagehorizont (Jahre)").fill("5");
  await modal.getByRole("button", { name: "Profil speichern" }).click();  // Betrag (Sitzung) und Profil (neue Version)
  await expect(page.locator("#profileCard")).toContainText("5 Jahre");
  await expect(page.locator("#amountValue")).toHaveText("20.000 €");

  // Vorschlag „Prüfe die Geeignetheit von …“ füllt das Eingabefeld; ohne Produktname kommt eine Rückfrage mit Katalog
  const assessChip = page.getByRole("button", { name: "Prüfe die Geeignetheit von …" });
  await assessChip.click();
  await expect(page.locator("#chatInput")).toHaveValue("Prüfe die Geeignetheit von ");
  await page.getByRole("button", { name: "Senden" }).click();
  await expect(page.locator(".bubble.agent").last()).toContainText("Ihre Nachricht nennt aber keines");
  await expect(page.locator(".clarify").last().getByRole("button")).toHaveText(
    ["Nachhaltigkeitsfonds A", "Mischfonds B", "Technologie-ETF C", "Anleihefonds D"]);
  await assessChip.click();
  await page.locator("#chatInput").pressSequentially("Aktien-ETF.");
  await page.getByRole("button", { name: "Senden" }).click();
  const card = page.locator(".assessment-case");
  await expect(card).toContainText("20.000 €");
  await expect(card).toContainText("5 Jahre");
  await expect(card).toContainText("Moderat (C)");
  await expect(card).toContainText("Art. 54 Abs. 2 lit. a");
  await expect(card.locator(".assessment-checks .PASS")).toContainText("R-02");
  await expect(card.locator(".assessment-checks .FAIL")).toContainText("R-01");
  await expect(card).toContainText("Das Produkt überschreitet das zulässige Risikoniveau");
  await expect(checklist.locator('[data-stage="assessment"]')).toHaveAttribute("data-state", "done");
  await expect(page.locator("#progressList li > span:nth-child(2)")).toHaveText([
    "Kundenprofil prüfen", "Quellen recherchieren", "Geeignetheit prüfen", "Ergebnis erklären", "Beraterbestätigung",
  ]);
  await expect(page.locator("#progressList li").last()).toHaveAttribute("data-state", "wait");
  await expect(card.getByRole("button", { name: "Prüfergebnis prüfen" })).toBeEnabled();
  await page.reload();
  await card.getByRole("button", { name: "Prüfergebnis prüfen" }).click();
  await modal.getByRole("button", { name: "Bestätigen", exact: true }).click();
  await expect(card).toContainText("Prüfung bestätigt · B-001");
  await expect(checklist.locator('[data-stage="confirmation"]')).toHaveAttribute("data-state", "done");
  await expect(card).toContainText("nicht geeignet");
  // Ein Klick: Beratungsdokumentation der Sitzung als HTML (Documentation Service des Core)
  const [download] = await Promise.all([page.waitForEvent("download"),
    page.getByRole("link", { name: "Dokumentation" }).click()]);
  expect(download.suggestedFilename()).toMatch(/^Beratungsdokumentation_Kunde-1024_\d{4}-\d{2}-\d{2}_ses-\w+\.html$/);
  const documentation = await readFile(await download.path(), "utf8");
  for (const text of ["Aktien-ETF · Einzelprüfung · nicht geeignet", "5 Jahre", "Prüfergebnis bestätigt am",
    "SUITABILITY_REVIEWED", "Hash-Kette intakt"]) expect(documentation).toContain(text);
  await page.getByRole("button", { name: "Audit", exact: true }).click();
  const review = page.locator("#auditList li").filter({ hasText: "SUITABILITY_REVIEWED" });
  await review.getByText("Payload", { exact: true }).click();
  await expect(review.locator("pre")).toContainText("delvo-2017-565-art54-2a");
  await expect(page.locator("#chainStatus")).toContainText("Hash-Kette gültig");
  await page.reload();
  await expect(card).toContainText("Prüfung bestätigt · B-001");
  await page.locator("#chatInput").fill("Warum?");
  await page.getByRole("button", { name: "Senden" }).click();
  await expect(page.locator(".bubble.agent").last()).toContainText("Aktien-ETF ist nicht geeignet: R-01");
});
