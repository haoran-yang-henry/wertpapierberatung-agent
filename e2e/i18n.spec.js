import { expect, test } from "@playwright/test";

// Englische Oberfläche: Bedienung, Agent-Antworten und Schritte folgen der gewählten Sprache. Prüfergebnis und
// Begründung bleiben als formale Beratungsdokumentation deutsch und tragen in Englisch den Hinweis „Document in German“.
test.beforeAll(async ({ request }) => {
  const response = await request.post("http://127.0.0.1:18800/api/v1/dev/reset");
  expect(response.ok()).toBeTruthy();
});

test("advisor switches to English, checks a product and returns to German", async ({ page }) => {
  await page.goto("/");
  const html = page.locator("html");
  const checklist = page.locator("#checklist");
  await expect(html).toHaveAttribute("lang", "de");
  await expect(checklist).toContainText("Gültig");
  await expect(page.getByRole("button", { name: "DE", exact: true })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "EN", exact: true }).click();  // speichert die Wahl und lädt neu

  await expect(html).toHaveAttribute("lang", "en");
  await expect(page).toHaveTitle("AI Investment Advice · Prototype");
  await expect(page.getByRole("button", { name: "EN", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("#clientSelect option")).toHaveText(["Client 1024", "Client 2048"]);
  await expect(checklist).toContainText("Valid");
  await expect(page.locator(".tabs .tab")).toHaveText(["Progress", "LangGraph", "Architecture", "Audit"]);
  await expect(page.locator("#chatInput")).toHaveAttribute("placeholder", "Question or task for the assistant …");
  await expect(page.locator("#amountValue")).toHaveText(/^€\d{1,3}(,\d{3})*$/);
  const previous = await page.locator("#sessionId").textContent();
  await page.getByRole("button", { name: "New session" }).click();
  await expect(page.locator("#sessionId")).not.toHaveText(previous);
  await expect(page.locator("#quick button")).toHaveText([
    "Which products fit?", "Which rules apply to this consultation?", "Check the suitability of …", "What does risk class C mean?",
  ]);

  // Einzelprüfung ohne Produktname: englische Rückfrage, die Produkt-Buttons starten die Prüfung auf Englisch
  await page.getByRole("button", { name: "Check the suitability of …" }).click();
  await expect(page.locator("#chatInput")).toHaveValue("Check the suitability of ");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.locator(".bubble.agent").last()).toContainText("You want to check a single product, but your message doesn't name one.");
  const products = page.locator(".clarify").last().getByRole("button");
  await expect(products).toHaveText(["Nachhaltigkeitsfonds A", "Mischfonds B", "Technologie-ETF C", "Anleihefonds D"]);
  await products.filter({ hasText: "Mischfonds B" }).click();
  await expect(page.locator(".bubble.advisor").last()).toHaveText("Check the suitability of Mischfonds B.");

  const card = page.locator(".assessment-case");
  await expect(card.locator("h4").filter({ hasText: "Explain the result" }).locator(".doc-lang")).toHaveText("Document in German");
  await expect(card.locator(".assessment-checks")).toContainText("R-01");
  await expect(page.locator("#progressList li > span:nth-child(2)")).toHaveText([
    "Check client profile", "Research sources", "Check suitability", "Explain result", "Advisor confirmation",
  ]);
  await card.getByRole("button", { name: "Review assessment" }).click();
  await page.locator("#modal").getByRole("button", { name: "Confirm", exact: true }).click();
  await expect(card).toContainText("Assessment confirmed · B-001");
  await expect(page.locator(".bubble.agent").last()).toContainText("The assessment was confirmed and recorded in the audit trail.");
  await expect(checklist.locator('[data-stage="confirmation"]')).toHaveAttribute("data-state", "done");
  await expect(page.getByRole("link", { name: "Documentation" })).toHaveAttribute("title",
    "Download the advisory documentation of this session (HTML, in German, print-ready)");

  // Empfehlung: Begründung bleibt deutsch (Dokument), Rahmen und Legende englisch
  await page.getByRole("button", { name: "Which products fit?" }).click();
  const rationale = page.locator(".card.explanation").last();
  await expect(rationale.locator("h3")).toContainText("Rationale");
  await expect(rationale.locator(".doc-lang")).toHaveText("Document in German");
  await expect(rationale).toContainText("Risikohinweis");
  await expect(page.locator("#runState")).toHaveText("");
  await page.getByRole("button", { name: "LangGraph" }).click();
  await expect(page.locator("#flowLegend")).toContainText("AI · LLM");

  // Zurück auf Deutsch: Oberfläche deutsch, keine Dokument-Kennzeichnung; der Verlauf bleibt in seiner Sprache
  await page.getByRole("button", { name: "DE", exact: true }).click();
  await expect(html).toHaveAttribute("lang", "de");
  await expect(page.getByRole("button", { name: "Neue Sitzung" })).toBeVisible();
  await expect(page.locator(".assessment-case")).toContainText("Prüfung bestätigt · B-001");
  await expect(page.locator(".doc-lang")).toHaveCount(0);
  await expect(page.locator(".bubble.agent").filter({ hasText: "The assessment was confirmed" })).toHaveCount(1);
});
