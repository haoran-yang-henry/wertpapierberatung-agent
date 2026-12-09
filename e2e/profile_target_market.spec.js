import { expect, test } from "@playwright/test";

// Kunde 2048 ist im Seed absichtlich veraltet (V-02) und hat das Anlageziel Kapitalerhalt.
test.beforeAll(async ({ request }) => {
  const r = await request.post("http://127.0.0.1:18800/api/v1/dev/reset");
  expect(r.ok()).toBeTruthy();
});

test("outdated profile is shown up front; target-market fields are edited from fixed choices", async ({ page }) => {
  await page.goto("/");
  await page.locator("#clientSelect").selectOption("2048");
  const card = page.locator("#profileCard");
  const modal = page.locator("#modal");
  const quick = page.locator("#quick button");
  await expect(card.locator(".profile-issues")).toContainText("V-02 Aktualität: Bestätigt am 10.05.2024 – älter als 24 Monate");
  await expect(card).toContainText("Kundengattung");
  await expect(card).toContainText("Kapitalerhalt");
  await expect(quick.first()).toHaveText("Kundenprofil prüfen …");

  await card.getByRole("button", { name: "Mit Kunde prüfen …" }).click();
  const target = modal.locator(".edit-target");
  await expect(target).toContainText("Den Zielmarkt legt der Emittent je Produkt fest (EMT)");
  await expect(target.getByLabel("Kundengattung")).toHaveValue("Privatkunde");
  await expect(target.getByLabel("Kenntnisstufe").locator("option")).toHaveText(["–", "Basis", "Erweitert", "Experte"]);
  await target.getByLabel("Kenntnisstufe").selectOption("Erweitert");
  await target.getByRole("checkbox", { name: "Vermögensaufbau" }).check();
  await modal.getByRole("button", { name: "Profil speichern" }).click();
  await expect(card.locator(".profile-issues")).toHaveCount(0);
  await expect(card).toContainText("Vermögensaufbau, Kapitalerhalt");
  await expect(card).toContainText("Profil v2");
  await expect(quick.first()).toHaveText("Welche Produkte passen?");

  await quick.first().click();
  const r05 = page.locator("table.matrix tr", { hasText: "R-05" }).last();
  // Kapitalerhalt liegt im negativen Zielmarkt des Technologie-ETF C, Vermögensaufbau im Zielmarkt von Fonds A
  await expect(r05.locator("td").nth(1)).toContainText("Privatkunde · Erweitert ≥ Basis · Vermögensaufbau");
  await expect(r05.locator("td").nth(3)).toContainText("Kapitalerhalt im negativen Zielmarkt");
  await expect(r05.locator("td").nth(4)).toContainText("Zielmarktdaten des Emittenten fehlen");
});

test("architecture tab shows slide-7 layers with live status and the MCP server's tools", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Architektur", exact: true }).click();
  const box = page.locator("#systemBox");
  await expect(box.locator(".sys-layer header b")).toHaveText(["Application Layer", "AI Layer", "Backend Layer",
    "Data & Integration Layer", "Security & Governance"]);
  await expect(box.locator(".sys-layer li", { hasText: "LLM Service" }).locator(".sys-pill")).toHaveText("aus");
  const capability = box.locator(".sys-layer li", { hasText: "Capability Interface" });
  await expect(capability.locator(".sys-pill")).toHaveText("aktiv");  // MCP-Server advisory-core antwortet live
  await expect(capability).toContainText("6 Lese-Tools");
  await expect(box.locator(".sys-layer li", { hasText: "Zielmarktdaten (EMT)" }).locator(".sys-pill")).toHaveText("Demo-Daten");
  await expect(box.locator(".sys-tools code")).toHaveText(["get_profile_summary", "get_assessment", "get_recommendation",
    "get_rules", "search_regulations", "search_products"]);
  await expect(box.locator(".sys-skills code")).toContainText(["router@4", "extraction@1"]);
});

test("an older agent service is announced instead of an empty LangGraph view", async ({ page }) => {
  await page.route("**/agent/config", (route) => route.fulfill({ json: { llm_online: false } }));
  await page.route("**/agent/graph", (route) => route.fulfill({ json: { mermaid: "graph TD" } }));
  await page.goto("/");
  await expect(page.locator("#appBanner")).toContainText("älter als diese Oberfläche");
  await page.getByRole("button", { name: "LangGraph", exact: true }).click();
  await expect(page.locator("#flowBox")).toContainText("keine Topologie");
});
