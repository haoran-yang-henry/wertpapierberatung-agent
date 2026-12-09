import { expect, test } from "@playwright/test";

// Gegen den Agent mit Fehlerinjektion (e2e/fault_agent.py) – gleicher Core wie die übrigen Tests.
const FAULT = "http://127.0.0.1:18820";

async function open(page, request, faults) {
  await request.post(`${FAULT}/__faults`, { data: { drop_after: 0, lose_confirm: false, slow_assess: 0, ...faults } });
  await page.goto(`${FAULT}/`);
  await expect(page.locator("#checklist")).toContainText("Gültig");
}

function watchReattach(page) {
  const urls = [];
  page.on("request", (r) => { if (/\/runs\/run-[^/]+\/events/.test(r.url())) urls.push(r.url()); });
  return urls;
}

test("dropped SSE stream: UI re-attaches and the run completes", async ({ page, request }) => {
  await open(page, request, { drop_after: 6, slow_assess: 0.2 });
  const reattached = watchReattach(page);
  await page.locator("#quick button").nth(0).click();
  await expect(page.locator(".fitnum").first()).toHaveText("Fit 0,805");
  await expect(page.locator("#feed .meta-line").last()).toContainText("COMPLETED");
  expect(reattached.length).toBeGreaterThan(0);
  expect(reattached[0]).toMatch(/after=6$/);
  await expect(page.locator(".bubble.error")).toHaveCount(0);
});

test("reload during a run: page follows the still running run", async ({ page, request }) => {
  await open(page, request, { slow_assess: 1.5 });
  const reattached = watchReattach(page);
  await page.locator("#quick button").nth(0).click();
  await expect(page.locator('#checklist [data-stage="assessment"]')).toHaveAttribute("data-state", "active");
  await expect(page.locator("#steps")).toContainText("Vorbedingungen prüfen");
  await page.reload();
  await expect(page.locator(".fitnum").first()).toHaveText("Fit 0,805");
  expect(reattached.length).toBeGreaterThan(0);
  await expect(page.locator(".bubble.error")).toHaveCount(0);
});

test("starting a new session detaches old chat and status updates", async ({ page, request }) => {
  await open(page, request, { slow_assess: 1.5 });
  const sessionId = page.locator("#sessionId");
  const old = await sessionId.textContent();
  await page.locator("#quick button").nth(0).click();
  const assessment = page.locator('#checklist [data-stage="assessment"]');
  await expect(assessment).toHaveAttribute("data-state", "active");
  await page.getByRole("button", { name: "Neue Sitzung" }).click();
  await expect(sessionId).not.toHaveText(old);
  await expect.poll(async () => {
    const snapshot = await (await request.get(`${FAULT}/agent/sessions/${old}`)).json();
    return snapshot.values.recommendation?.has_explanation;
  }).toBe(true);
  await expect(assessment).toHaveAttribute("data-state", "pending");
  await expect(page.locator(".fitnum, .bubble.error")).toHaveCount(0);
});

// Anlagebetrag nur im Profilbereich: „Bearbeiten“ → nur der Betrag geändert → keine neue Profilversion.
async function setAmount(page, value) {
  await page.getByRole("button", { name: "Bearbeiten" }).click();
  const modal = page.locator("#modal");
  await modal.getByLabel("Anlagebetrag (€)").fill(value);
  await modal.getByRole("button", { name: "Anlagebetrag übernehmen" }).click();
  await expect(modal).toBeHidden();
}

test("switching customers restores only their own session, amount and audit", async ({ page, request }) => {
  await open(page, request, { slow_assess: 1.5 });
  const select = page.getByLabel("Kunde", { exact: true });
  const amount = page.locator("#amountValue");
  const sessionId = page.locator("#sessionId");
  const profile = page.locator("#profileCard");
  const audit = page.locator("#auditList");

  await expect(page.locator(".topbar")).not.toContainText("Anlagebetrag");
  await page.getByRole("button", { name: "Neue Sitzung" }).click();
  await expect(page.locator("#sendBtn")).toBeEnabled();
  const version = await profile.locator(".profile-meta").textContent();
  await setAmount(page, "20000");
  await expect(amount).toHaveText("20.000 €");
  await expect(profile.locator(".profile-meta")).toHaveText(version);  // Betrag gehört zur Sitzung, nicht zum Profil
  await expect(page.locator("#sessionList .session-item.current")).toContainText("20.000 €");
  const first = await sessionId.textContent();
  await page.getByRole("button", { name: "Welche Produkte passen?", exact: true }).click();
  await expect(page.locator('#progressList li[data-state="active"]')).toContainText("Geeignetheit prüfen");

  await select.selectOption("2048");
  await expect(profile).toContainText("Kunde 2048");
  await expect(profile).toContainText("Kapitalerhalt");
  await expect(amount).toHaveText("offen");
  await expect(page.locator("#progressList li")).toHaveCount(0);
  await page.getByRole("button", { name: "Neue Sitzung" }).click();
  await expect(page.locator("#sendBtn")).toBeEnabled();
  await setAmount(page, "8000");
  await expect(amount).toHaveText("8.000 €");
  const second = await sessionId.textContent();
  expect(second).not.toEqual(first);
  await page.getByRole("button", { name: "Audit", exact: true }).click();
  await expect(audit).toContainText("SESSION_STARTED");
  const started = audit.locator("li").filter({ hasText: "SESSION_STARTED" });
  await expect(started.locator("pre")).toContainText('"client_id": "2048"');
  await expect(audit).not.toContainText("RECOMMENDATION_PROPOSED");
  expect((await request.get(`${FAULT}/agent/audit`)).status()).toBe(422);

  await expect.poll(async () => {
    const snapshot = await (await request.get(`${FAULT}/agent/sessions/${first}`)).json();
    return snapshot.values.recommendation?.has_explanation;
  }).toBe(true);
  await expect(page.locator(".bubble.advisor, .fitnum")).toHaveCount(0);
  await page.reload();
  await expect(select).toHaveValue("2048");
  await expect(sessionId).toHaveText(second);
  await expect(amount).toHaveText("8.000 €");

  await select.selectOption("1024");
  await expect(sessionId).toHaveText(first);
  await expect(profile).toContainText("Kunde 1024");
  await expect(amount).toHaveText("20.000 €");
  await expect(page.locator(".fitnum").first()).toHaveText("Fit 0,805");
  await expect(page.locator("#progressList")).toContainText("Empfehlung erstellen");
  // LangGraph-Pfad der wiederhergestellten Sitzung: aus dem gespeicherten Verlauf, nicht aus dem anderen Kunden
  await page.getByRole("button", { name: "LangGraph", exact: true }).click();
  await expect(page.locator("#flowTurns .turn")).toHaveText(["✓1 · Empfehlung"]);
  await expect(page.locator('#flowBox [data-node="recommend"]')).toHaveClass(/s-done/);
  await expect(page.locator('#flowBox [data-node="qa_agent"]')).toHaveClass(/s-idle/);
});

test("lost Core response after commit: continue run, confirmation written once", async ({ page, request }) => {
  await open(page, request, { lose_confirm: true });
  const quick = page.locator("#quick button");
  await quick.nth(0).click();
  await expect(page.locator(".fitnum").first()).toHaveText("Fit 0,805");
  // nur Fonds A: geeignet unabhängig davon, ob ein anderer Test das Profil schon auf 5 Jahre geändert hat
  await page.locator("#chatInput").fill("30.000 € in Fonds A");
  await page.locator("#sendBtn").click();
  const modal = page.locator("#modal");
  await modal.getByRole("button", { name: "Bestätigen", exact: true }).click();
  await expect(page.locator(".bubble.error").last()).toContainText("Antwort nach dem Commit verloren");
  const banner = page.locator("#recoverBox");
  await expect(banner).toContainText("Der letzte Lauf wurde unterbrochen");

  await expect(quick.nth(1)).toBeDisabled();

  await banner.getByRole("button", { name: "Lauf fortsetzen" }).click();
  await expect(page.locator("#checklist")).toContainText("Auswahl bestätigt");
  await expect(page.getByText(/3\.000 € ≤ 20\.000 €/).first()).toBeVisible();
  await expect(banner).toHaveCount(0);
  const session = await page.locator("#sessionId").textContent();
  const audit = await (await request.get(`${FAULT}/agent/audit?session_id=${session}`)).json();
  const confirmed = audit.events.filter((e) => e.body.event_type === "RECOMMENDATION_CONFIRMED");
  expect(confirmed).toHaveLength(1);
  expect(audit.verify.valid).toBe(true);
});
