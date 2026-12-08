import { expect, test } from "@playwright/test";

// §6.9 UI-Vertrag: Der gestreamte Begründungsentwurf ist als „Entwurf · wird geprüft“ markiert und wird bei `guard`
// zurückgezogen; sichtbar bleibt nur die geprüfte Fassung. Im E2E ist das LLM offline (keine Tokens, gleich Vorlage),
// deshalb spielt der Test einen Ereignisstrom nach §6.9 ab. Die Guards selbst prüfen
// backend/tests/test_explanation_policy.py und agent/tests/test_llm_paths.py.
const BLOCKED = "Nachhaltigkeitsfonds A ist breiter gestreut als Technologie-ETF C.";
const CHECKED = "Nachhaltigkeitsfonds A passt zur Risikoklasse C und zur Nachhaltigkeitspräferenz des Kunden.";
const STEP = { node: "explain", component: "llm", label: "Begründung formulieren" };

const sse = (events) => events.map(([event, data], i) => `id: ${i + 1}\nevent: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join("");

test("§6.9: guard withdraws the streamed explanation draft", async ({ page }) => {
  // Der Strom kommt hier in einem Stück: Entwurf und Rückzug passieren im selben Task. Deshalb jede Begründungskarte
  // in Reihenfolge erfassen – eingefügte wie wieder entfernte – und danach prüfen.
  await page.addInitScript(() => {
    window.__drafts = [];
    const seen = (n) => {
      if (!(n instanceof Element)) return;
      for (const e of [n, ...n.querySelectorAll(".card.explanation")]) {
        if (e.matches(".card.explanation") && !window.__drafts.includes(e)) window.__drafts.push(e);
      }
    };
    new MutationObserver((records) => {
      for (const r of records) { r.addedNodes.forEach(seen); r.removedNodes.forEach(seen); }
    }).observe(document, { childList: true, subtree: true });
  });
  await page.route("**/agent/sessions/*/messages", (route) => route.fulfill({
    status: 200,
    contentType: "text/event-stream",
    body: sse([
      ["run_started", { run_id: "run-guard-ui" }],
      ["plan", { intent: "RECOMMEND", confidence: 0.93, router_model: "test", steps: [
        { id: "explain", label: "Begründung formulieren", component: "llm" },
        { id: "check_explanation", label: "Ausgabe-Guards prüfen", component: "f03" }] }],
      ["step_started", { step_id: "explain:1", ...STEP }],
      ["token", { node: "explain", text: BLOCKED.slice(0, 30) }],
      ["token", { node: "explain", text: BLOCKED.slice(30) }],
      ["step_completed", { step_id: "explain:1", ...STEP, duration_ms: 900, summary: "1 Absätze" }],
      ["guard", { attempt: 1, action: "retry",
                  violations: [{ guard: "G-01", product_id: "prd-a", message: "Nennt anderes Produkt: Technologie-ETF C" }] }],
      ["step_started", { step_id: "explain:2", ...STEP }],
      ["token", { node: "explain", text: CHECKED }],
      ["step_completed", { step_id: "explain:2", ...STEP, duration_ms: 800, summary: "1 Absätze" }],
      ["result", { type: "explanation", payload: { recommendation_id: "rec-guard-ui", text: CHECKED, paragraphs: [],
                   label: "KI-generierter Entwurf · vom Berater zu prüfen", generated_by: { model: "claude-sonnet-5-5" } } }],
      ["result", { type: "answer", payload: { intent: "RECOMMEND", text: CHECKED } }],
      ["run_completed", { run_id: "run-guard-ui", status: "COMPLETED" }],
    ]),
  }));

  await page.goto("/");
  await expect(page.locator("#sessionId")).toHaveText(/^ses-/);
  await page.locator("#quick button").first().click();

  const feed = page.locator("#feed");
  const guard = feed.locator(".card.guard");
  await expect(guard).toContainText("Ausgabe-Guard hat blockiert (Versuch 1)");
  await expect(guard).toContainText("neuer Versuch mit Feedback");
  await expect(guard).toContainText("G-01 · prd-a: Nennt anderes Produkt: Technologie-ETF C");
  const explanation = feed.locator(".card.explanation");
  await expect(explanation).toHaveCount(1);
  await expect(explanation.locator(".text")).toHaveText(CHECKED);
  await expect(explanation.locator(".label")).toHaveText("KI-generierter Entwurf · vom Berater zu prüfen · claude-sonnet-5-5");
  await expect(feed).not.toContainText(BLOCKED);

  const cards = await page.evaluate(() => window.__drafts.map((e) => ({
    label: e.querySelector(".label").textContent, text: e.querySelector(".text").textContent, shown: e.isConnected })));
  expect(cards).toEqual([
    { label: "Entwurf · wird geprüft (G-01…G-05)", text: BLOCKED, shown: false },  // gestreamt, dann zurückgezogen
    { label: "KI-generierter Entwurf · vom Berater zu prüfen · claude-sonnet-5-5", text: CHECKED, shown: true },
  ]);
});
