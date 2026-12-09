import { expect, test } from "@playwright/test";

// Mehrturn-Sitzung: gespeicherter Verlauf (agent.transcript), LangGraph-Pfad je Turn, Sitzungswechsel, F01-Notiz.
test.beforeAll(async ({ request }) => {
  const r = await request.post("http://127.0.0.1:18800/api/v1/dev/reset");
  expect(r.ok()).toBeTruthy();
});

const feedOrder = (page) => page.locator("#feed > *").evaluateAll((nodes) => nodes.map((n) => {
  if (n.classList.contains("bubble")) return n.classList.contains("advisor") ? "advisor" : "agent";
  if (n.classList.contains("hitl-marker")) return "hitl";
  if (n.querySelector("table.matrix")) return "matrix";
  if (n.querySelector(".fitnum")) return "recommendation";
  if (n.querySelector(".card.explanation") || n.matches(".card.explanation")) return "explanation";
  if (n.querySelector("table.changes")) return "extraction";
  return null;
}).filter(Boolean));

test("reload replays the conversation in order and shows the LangGraph path per turn", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("#sessionId")).toHaveText(/^ses-/);
  await page.getByRole("button", { name: "Neue Sitzung" }).click();
  await expect(page.locator("#sendBtn")).toBeEnabled();
  const chat = page.locator("#chatInput");
  await page.locator("#quick button").first().click();
  await expect(page.locator(".fitnum")).toHaveText(["Fit 0,805", "Fit 0,530"]);
  await chat.fill("Warum nicht der Technologie-ETF C?");
  await page.getByRole("button", { name: "Senden" }).click();
  await expect(page.locator(".bubble.agent").last()).toContainText("R-07");
  await expect(page.locator("#sendBtn")).toBeEnabled();
  const live = await feedOrder(page);
  expect(live).toEqual(["agent", "advisor", "matrix", "recommendation", "explanation", "advisor", "agent"]);

  await page.reload();
  await expect(page.locator(".bubble.agent").last()).toContainText("R-07");
  expect(await feedOrder(page)).toEqual(live);  // vorher: erst alle Nachrichten, dann alle Karten

  await page.getByRole("button", { name: "LangGraph", exact: true }).click();
  const turns = page.locator("#flowTurns .turn");
  await expect(turns).toHaveText(["✓1 · Empfehlung", "✓2 · Rückfrage"]);
  await expect(turns.nth(1)).toHaveAttribute("aria-pressed", "true");
  const node = (id) => page.locator(`#flowBox [data-node="${id}"]`);
  await expect(node("qa_agent")).toHaveClass(/s-done/);
  await expect(node("assess_product")).toHaveClass(/s-idle/);  // Rückfrage nutzt die vorhandenen Prüfungen
  await turns.first().click();
  await expect(node("assess_product")).toHaveClass(/s-done/);
  await expect(node("assess_product").locator(".fbadge text")).toHaveText("×4");  // Send-Fan-out je Produkt
  await expect(node("qa_agent")).toHaveClass(/s-idle/);
  await node("assess_product").click();
  const detail = page.locator("#flowDetail");
  await expect(detail).toContainText("Rule Engine");
  await expect(detail).toContainText("4× ausgeführt");
  await detail.getByRole("button", { name: /^sa-/ }).first().click();
  await expect(page.locator("#modal .record-data")).toContainText('"criteria"');
});

test("session list switches between sessions; F01 note runs through the profile confirmation", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("#sessionId")).toHaveText(/^ses-/);
  const first = await page.locator("#sessionId").textContent();
  const sessions = page.locator("#sessionList .session-item");
  await expect(sessions.first()).toHaveClass(/current/);

  await page.getByRole("button", { name: "Neue Sitzung" }).click();
  await expect(page.locator("#sessionId")).not.toHaveText(first);
  await expect(sessions.first()).toHaveClass(/current/);
  await expect(sessions.first()).toContainText("Noch keine Anfrage");

  await page.getByRole("button", { name: "Hinzufügen" }).click();
  const menu = page.getByRole("menu", { name: "Hinzufügen" });
  await menu.getByText("MCP-Server", { exact: true }).click();
  await expect(menu.locator(".plus-entry", { hasText: "Advisory Core" })).toContainText("aktiv");  // live über tools/list
  await expect(menu.locator(".plus-entry", { hasText: "Advisory Core" })).toContainText("6 Lese-Tools");
  await expect(menu.locator(".plus-entry", { hasText: "Marktdaten" })).toContainText("geplant");
  await menu.getByText("Plugins", { exact: true }).click();
  await expect(menu).toContainText("Beratungsdokumentation 0.1.0");
  await expect(menu).toContainText("nach Freigabe");
  await page.keyboard.press("Escape");
  await expect(menu).toBeHidden();
  await page.getByRole("button", { name: "Hinzufügen" }).click();
  await page.getByRole("menuitem", { name: /Gesprächsnotiz anhängen/ }).click();
  await expect(menu).toBeHidden();
  const modal = page.locator("#modal");
  await modal.getByRole("button", { name: "Beispielnotiz laden" }).click();
  await expect(modal.locator("textarea")).toHaveValue(/Festgeld/);
  await modal.getByRole("button", { name: "Notiz auswerten", exact: true }).click();
  await expect(modal).toContainText("Profiländerungen bestätigen");
  await expect(page.locator(".bubble.advisor.note")).toContainText("Gesprächsnotiz");
  const create = modal.getByRole("button", { name: "Profil v4 anlegen" });
  const value = modal.locator('input[placeholder="z. B. 8 Jahre"]');
  await expect(create).toBeDisabled();
  await modal.getByRole("radio", { name: "Ändern" }).check();
  await expect(create).toBeDisabled();  // „Ändern“ ohne Wert würde der Core ablehnen (422)
  await value.fill("8 Jahre");
  await expect(create).toBeEnabled();
  await value.fill("");
  await modal.getByRole("radio", { name: "Ablehnen" }).check();
  await modal.locator('input[placeholder="Begründung / Kundenaussage"]').fill("Kunde bestätigt 10 Jahre");
  await modal.getByRole("button", { name: "Profil v4 anlegen" }).click();
  await expect(page.locator("#checklist")).toContainText("Gültig");
  await expect(page.locator("#profileCard")).toContainText("10 Jahre");
  await expect(sessions.first()).toContainText("Gesprächsnotiz (F01)");
  await expect(page.locator(".bubble.advisor").last()).toHaveText("Entscheidungen zur Notiz übernommen");
  await expect(page.locator("#sendBtn")).toBeEnabled();
  const live = await feedOrder(page);
  expect(live.slice(0, 5)).toEqual(["agent", "advisor", "extraction", "hitl", "advisor"]);

  await page.reload();
  await expect(page.locator("#profileCard")).toContainText("10 Jahre");
  await expect.poll(() => feedOrder(page)).toEqual(live);
  await page.getByRole("button", { name: "LangGraph", exact: true }).click();
  await expect(page.locator("#flowTurns .turn")).toHaveText(["✓1 · Notiz (F01)"]);  // Fortsetzung gehört zum Turn
  await expect(page.locator('#flowBox [data-node="apply_profile_changes"]')).toHaveClass(/s-done/);

  await page.locator(`#sessionList .session-item[title="${first}"]`).click();
  await expect(page.locator("#sessionId")).toHaveText(first);
  await expect(page.locator(`#sessionList .session-item[title="${first}"]`)).toHaveClass(/current/);
});
