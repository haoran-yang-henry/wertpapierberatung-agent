import { expect, test } from "@playwright/test";

// Erwartet Profil v3: Demo-Daten vorher zurücksetzen, damit der Lauf auch auf einer wiederverwendeten Postgres-DB stimmt.
test.beforeAll(async ({ request }) => {
  const r = await request.post("http://127.0.0.1:18800/api/v1/dev/reset");
  expect(r.ok()).toBeTruthy();
});

test("advisor can edit, confirm a selection and start a clean session", async ({ page }) => {
  await page.goto("/");
  const checklist = page.locator("#checklist");
  const modal = page.locator("#modal");
  const quick = page.locator("#quick button");
  const chat = page.locator("#chatInput");
  const sessionId = page.locator("#sessionId");
  await expect(checklist).toContainText("Gültig");
  await expect(quick).toHaveText(["Welche Produkte passen?", "Welche Regeln gelten für diese Beratung?",
    "Prüfe die Geeignetheit von …", "Was bedeutet Risikoklasse C?"]);
  const session = await sessionId.textContent();
  await expect(page.getByText("Gesprächsnotiz", { exact: true })).toHaveCount(0);
  await expect(page.locator("#profileCard")).not.toContainText("V-01");
  await page.locator("#chatInput").fill("Hallo");
  await page.getByRole("button", { name: "Senden" }).click();
  await expect(page.locator(".bubble.agent").last()).toContainText("Hallo!");
  await expect(checklist.locator('[data-stage="assessment"]')).toHaveAttribute("data-state", "pending");

  await page.locator("#chatInput").fill("eine Empfehlung");
  await page.getByRole("button", { name: "Senden" }).click();
  const matrix = page.locator("table.matrix");
  await expect(matrix.getByRole("columnheader", { name: /Technologie-ETF C/ })).toContainText("nicht geeignet");
  await expect(page.locator(".fitnum")).toHaveText(["Fit 0,805", "Fit 0,530"]);
  // Nach der Empfehlung schlagen die Chips Folgefragen zum Ergebnis vor
  await expect(quick).toHaveText(["Vergleiche Nachhaltigkeitsfonds A und Mischfonds B.",
    "Warum ist Technologie-ETF C nicht geeignet?", "Auswahl erfassen …", "Prüfe die Geeignetheit von …",
    "Welche Regeln gelten für diese Beratung?"]);
  await quick.filter({ hasText: "Auswahl erfassen" }).click();
  await expect(chat).toHaveValue("25.000 € in Nachhaltigkeitsfonds A, 25.000 € in Mischfonds B");
  await chat.fill("");
  await quick.filter({ hasText: "Welche Regeln gelten" }).click();
  await expect(page.locator(".bubble.agent").last()).toContainText("Fundstellen");
  await chat.fill("Warum nicht der Technologie-ETF C?");
  await page.getByRole("button", { name: "Senden" }).click();
  await expect(page.locator(".bubble.agent").last()).toContainText("R-07");
  await chat.fill("Warum ist Fonds A geeignet?");
  await page.getByRole("button", { name: "Senden" }).click();
  await expect(page.locator(".bubble.agent").last()).toContainText("Nachhaltigkeitsfonds A ist geeignet");
  await expect(page.getByRole("button", { name: "Senden" })).toBeEnabled();
  await page.reload();
  await chat.fill("Und das andere?");
  await page.getByRole("button", { name: "Senden" }).click();
  await expect(page.locator(".bubble.agent").last()).toContainText("Mischfonds B ist geeignet");
  await chat.fill("30.000 € in Fonds A, 20.000 € in Mischfonds B");
  await page.getByRole("button", { name: "Senden" }).click();
  await expect(checklist).toContainText("Auswahl offen");
  await page.reload();
  await expect(modal).toContainText("Auswahl bestätigen");
  await expect(page.locator("#steps")).toContainText("Geeignetheit prüfen");
  await expect(matrix).toBeVisible();
  const amounts = modal.getByRole("spinbutton");
  await amounts.first().fill("35000");
  await expect(modal.getByRole("status")).toContainText("übersteigt den Planbetrag");
  await amounts.first().fill("30000");
  await modal.getByRole("button", { name: "Bestätigen", exact: true }).click();
  await expect(checklist).toContainText("Auswahl bestätigt");
  await expect(page.getByText(/3\.000 € \+ 4\.000 € = 7\.000 € ≤ 20\.000 €/).first()).toBeVisible();
  await page.getByText("Technische Details", { exact: true }).click();
  await page.getByRole("button", { name: /^sa-/ }).first().click();
  await expect(modal.locator(".record-data")).toContainText('"criteria"');
  await modal.getByRole("button", { name: "Schließen" }).click();
  await page.getByRole("button", { name: "Audit", exact: true }).click();
  await expect(page.locator("#chainStatus")).toContainText("Hash-Kette gültig");

  await page.getByRole("button", { name: "Bearbeiten" }).click();
  await modal.getByLabel("Anlagehorizont (Jahre)").fill("5");
  await modal.getByRole("button", { name: "Profil speichern" }).click();
  await expect(page.locator("#profileCard")).toContainText("5 Jahre");
  await expect(checklist).not.toContainText("Auswahl bestätigt");
  await quick.nth(0).click();
  await expect(matrix.last().getByRole("columnheader", { name: /Mischfonds B/ })).toContainText("nicht geeignet");
  await expect(page.locator(".result:has(.fitnum)").last().locator(".fitnum")).toHaveCount(1);
  await page.locator("#chatInput").fill("30.000 € in Fonds A");
  await page.getByRole("button", { name: "Senden" }).click();
  await expect(modal).toContainText("Auswahl bestätigen");
  await modal.getByRole("button", { name: "Später" }).click();
  await page.getByRole("button", { name: "Neue Sitzung" }).click();
  await expect(sessionId).not.toHaveText(session);
  await expect(matrix).toHaveCount(0);
  await expect(checklist.locator('[data-stage="assessment"]')).toHaveAttribute("data-state", "pending");
  await page.reload();
  await expect(checklist.locator('[data-stage="profile"]')).toHaveAttribute("data-state", "done");
  await expect(page.locator(".bubble.advisor")).toHaveCount(0);
  await chat.fill("Und das andere?");
  await page.getByRole("button", { name: "Senden" }).click();
  await expect(page.locator(".bubble.agent").last()).toContainText("Welches Produkt meinen Sie?");
});
