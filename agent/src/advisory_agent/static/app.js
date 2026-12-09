/* Berater-UI des Prototyps: SSE-Protokoll v1 (Spec §6.9) → Chat, Ergebniskarten, LangGraph-Trace, HITL, Audit. */
"use strict";

const $ = (s) => document.querySelector(s);
const el = (tag, attrs = {}, ...kids) => {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") n.className = v;
    else if (k === "html") n.innerHTML = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) n.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid !== null && kid !== undefined) n.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  return n;
};
// Texte stehen auf Deutsch im Code; t() aus i18n.js liefert sie in der gewählten Sprache (LANG, LOCALE).
const fmtEur = (v) => v == null ? "–" : t("{amount} €", { amount: Number(v).toLocaleString(LOCALE, { maximumFractionDigits: 2 }) });
const fmtNum = (v, d = 2) => Number(v).toLocaleString(LOCALE, { minimumFractionDigits: d, maximumFractionDigits: d });
const STATUS_TEXT = { SUITABLE: t("geeignet"), NOT_SUITABLE: t("nicht geeignet"), REVIEW_REQUIRED: t("Prüfung erforderlich") };
const API_VERSION = 3;  // muss zu /agent/config passen: sonst läuft noch ein älterer Agent-Dienst mit neuen Dateien
const RECOMMEND_PROMPT = t("Welche Produkte passen?");
const RULES_PROMPT = t("Welche Regeln gelten für diese Beratung?");
const ASSESS_PROMPT = t("Prüfe die Geeignetheit von ");  // F02-Einzelprüfung: Produktname wird ergänzt
const RULE_HINT = {
  "R-04": t("Kenntnisse und Erfahrungen des Kunden zur Produktkategorie (Kundenprofil)"),
  "R-05": t("Zielmarkt des Emittenten (EMT), abgeglichen mit Kundengattung, Kenntnisstufe und Anlagezielen aus dem Kundenprofil"),
};
// Begründung, Prüfungserläuterung und Regeltexte bleiben deutsch (Dokumentation, Core) – in Englisch markiert
const docTag = () => LANG === "en"
  ? el("span", { class: "tag doc-lang", title: "Formal advisory record: kept in German, like the rule texts from the Core" },
    "Document in German") : null;

const S = { session: null, running: false, creating: false, run: null, navigation: 0,
  streamController: null, streamDone: null, values: {}, pending: null, activeSteps: new Map(), progressSteps: new Map() };
const STEP_STAGE = {
  load_context: "profile", extract_profile: "profile", apply_profile_changes: "profile",
  plan_assessments: "assessment", assess_product: "assessment", collect_assessments: "assessment",
  recommend: "recommendation", explain: "recommendation", check_explanation: "recommendation",
  confirm_selection: "confirmation", recheck_and_confirm: "confirmation",
  run_assessment: "assessment", confirm_assessment: "confirmation",
};
const PROGRESS_PHASE = Object.fromEntries(Object.entries({
  load_context: "Kundenprofil prüfen", extract_profile: "Kundenprofil prüfen", profile_blocked: "Kundenprofil prüfen",
  research_assessment: "Quellen recherchieren", plan_assessments: "Geeignetheit prüfen", assess_product: "Geeignetheit prüfen",
  collect_assessments: "Geeignetheit prüfen", run_assessment: "Geeignetheit prüfen",
  recommend: "Empfehlung erstellen", explain: "Ergebnis erklären", check_explanation: "Ergebnis erklären",
  explain_assessment: "Ergebnis erklären", confirm_selection: "Beraterbestätigung", recheck_and_confirm: "Beraterbestätigung",
  confirm_assessment: "Beraterbestätigung", confirm_profile: "Beraterbestätigung", apply_profile_changes: "Beraterbestätigung",
  qa_agent: "Rückfrage beantworten", out_of_scope: "Anfrage klären",
}).map(([node, phase]) => [node, t(phase)]));
const PROGRESS_STATUS = { done: t("Erledigt"), active: t("Läuft"), wait: t("Offen"), failed: t("Unterbrochen") };
const PROGRESS_PRIORITY = { done: 0, active: 1, wait: 2, failed: 3 };

// ------------------------------------------------------------------ HTTP / SSE

// Accept-Language: Der Agent antwortet in der Sprache der Oberfläche (Antworten, Schritte, Ablehnungen).
const HEADERS = { "content-type": "application/json", "accept-language": LANG };
// Agent Service: gleicher Ursprung (lokal, Cloud Run) oder die URL aus config.js (Oberfläche auf GitHub Pages)
const API_BASE = String(window.ADVISORY_CONFIG?.apiBase || "").replace(/\/+$/, "");
const ACCESS_KEY = "advisory.accessCode";

// Jeder Aufruf des Agent Service läuft hierüber: Basis-URL und – im öffentlichen Deployment – der Zugangscode als
// Header. 401 heißt: Code fehlt, ist falsch oder wurde geändert → Eingabedialog.
async function apiFetch(path, init = {}) {
  const code = localStorage.getItem(ACCESS_KEY);
  const r = await fetch(API_BASE + path, { ...init, headers: code ? { ...init.headers, "x-access-code": code } : init.headers });
  if (r.status === 401) askAccessCode(Boolean(code));
  return r;
}

async function api(path, opts = {}) {
  const r = await apiFetch(path, { ...opts, headers: { ...HEADERS, ...opts.headers } });
  const body = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw Object.assign(new Error(errorDetail(body, r.statusText)), { status: r.status, body });
  return body;
}

// Öffentliches Deployment: Zugangscode einmal eingeben; er bleibt in diesem Browser (localStorage). Der Dialog lässt
// sich nicht schließen; nach der Prüfung über /agent/access lädt die Seite neu.
let accessAsked = false;
function askAccessCode(rejected) {
  if (accessAsked) return;
  accessAsked = true;
  localStorage.removeItem(ACCESS_KEY);
  const input = el("input", { type: "password", name: "access-code", autocomplete: "current-password", required: true,
    "aria-label": t("Zugangscode") });
  const error = el("p", { class: "access-error", role: "alert" }, rejected ? t("Der Zugangscode ist nicht mehr gültig.") : "");
  const submit = el("button", { type: "submit", class: "btn primary" }, t("Weiter"));
  const form = el("form", { class: "access-form" },
    el("p", {}, t("Dieser Prototyp ist geschützt. Bitte den Zugangscode eingeben.")), input, error,
    el("div", { class: "foot" }, submit));
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    submit.disabled = true;
    const code = input.value.trim();
    const r = await fetch(`${API_BASE}/agent/access`, { headers: { "x-access-code": code, "accept-language": LANG } }).catch(() => null);
    if (r?.ok) { localStorage.setItem(ACCESS_KEY, code); location.reload(); return; }
    error.textContent = r?.status === 401 ? t("Der Zugangscode ist falsch.") : t("Agent-Dienst nicht erreichbar.");
    submit.disabled = false;
    input.select();
  });
  $("#modal").dataset.locked = "true";
  $("#modalCard").replaceChildren(el("h3", {}, t("Zugangscode")), form);
  $("#modal").classList.remove("hidden");
  input.focus();
}

function errorDetail(body, fallback) {
  return Array.isArray(body?.detail) ? body.detail.map((item) => item.msg).join(" · ") : body?.detail || fallback;
}

// Läufe laufen serverseitig unabhängig von der Verbindung weiter (runs.py). Jedes SSE-Ereignis trägt eine ID;
// bricht die Verbindung ab, hängt sich die UI mit after=<letzte ID> wieder an den laufenden Lauf an.
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function readSse(response, track) {
  const reader = response.body.getReader(), dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buf = (buf + dec.decode(value, { stream: true })).replace(/\r\n/g, "\n");
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const raw = buf.slice(0, i); buf = buf.slice(i + 2);
      let event = "message", id = null; const data = [];
      for (const line of raw.split("\n")) {
        if (!line || line.startsWith(":")) continue;
        const [k, ...rest] = line.split(":"); const v = rest.join(":").replace(/^ /, "");
        if (k === "event") event = v; else if (k === "data") data.push(v); else if (k === "id") id = Number(v);
      }
      if (!data.length) continue;
      if (track.signal.aborted) return;
      const payload = JSON.parse(data.join("\n"));
      if (id) track.lastId = id;
      if (event === "run_started") track.runId = payload.run_id;
      if (event === "run_completed") track.completed = true;
      handle(event, payload, track);
    }
  }
}

function problemText(status, text) {
  try { return errorDetail(JSON.parse(text), text); } catch { return `${status}: ${text}`; }
}

async function reattach(track) {
  for (let attempt = 1; !track.signal.aborted && !track.completed && attempt <= 5; attempt++) {
    $("#runState").textContent = t("Verbindung unterbrochen – hänge mich wieder an ({n}/5) …", { n: attempt });
    await sleep(300 * attempt);
    const r = await apiFetch(`/agent/sessions/${track.sessionId}/runs/${track.runId}/events?after=${track.lastId}`,
      { headers: { accept: "text/event-stream", "accept-language": LANG }, signal: track.signal }).catch(() => null);
    if (r?.status === 404) return;  // anderer Prozess oder Neustart: Sitzungsstand laden, ggf. fortsetzen
    if (r?.ok) await readSse(r, track).catch(() => {});
  }
}

// Höchstens ein verfolgter Lauf zur Zeit. Ein neuer Stream – z. B. „Bestätigen“ direkt nach dem Interrupt, während
// der vorige Lauf noch Audit und Freigabe erledigt – wartet, bis der vorige Stream geschlossen ist (der Server gibt die
// Sitzung vor dem Stream-Ende frei). Der abgelöste Stream lädt den Stand dann nicht neu und setzt „läuft“ nicht zurück;
// das übernimmt der neuere, sonst überschriebe er mitten im neuen Lauf dessen Zustand.
function claimStream() {
  const previous = S.streamDone;
  let release;
  const mine = new Promise((resolve) => { release = resolve; });
  S.streamDone = mine;
  return { previous, release, latest: () => S.streamDone === mine };
}

async function stream(path, body) {
  const turn = claimStream();
  const sessionId = S.session.id;
  setRunning(true);
  await turn.previous;
  if (S.session?.id !== sessionId) return turn.release();  // inzwischen andere Sitzung: nichts mehr senden
  const controller = new AbortController();
  S.streamController = controller;
  const track = { runId: null, lastId: 0, completed: false, sessionId, signal: controller.signal };
  try {
    try {
      const r = await apiFetch(path, { method: "POST", headers: { ...HEADERS, accept: "text/event-stream" }, body: JSON.stringify(body), signal: track.signal });
      if (!r.ok) throw Object.assign(new Error(problemText(r.status, await r.text())), { rejected: true });
      await readSse(r, track);
    } catch (e) {
      if (e.rejected || !track.runId) throw e;  // Lauf nie gestartet: normale Fehlermeldung
    }
    if (!track.completed) await reattach(track);
    if (!track.completed) throw new Error(t("Der Lauf wurde unterbrochen. Der Sitzungsstand wird neu geladen."));
  } catch (e) {
    if (!track.signal.aborted) addBubble("error", e.rejected ? e.message : t("Verbindung fehlgeschlagen: {error}", { error: e.message }));
  } finally {
    await settleStream(track, turn);
  }
}

// Ende eines verfolgten Laufs: Stand neu laden und „läuft“ beenden – nur, wenn kein neuerer Stream schon wartet
async function settleStream(track, turn) {
  try {
    if (track.signal.aborted || !turn.latest()) return;
    try { await refreshState(!track.completed); } catch (e) {
      if (!track.signal.aborted) addBubble("error", t("Beratungsstatus nicht verfügbar: {error}", { error: e.message }));
    } finally {
      if (!track.signal.aborted && turn.latest()) setRunning(false);
    }
  } finally {
    turn.release();
  }
}

async function followActiveRun(run) {
  // Seite während eines Laufs neu geladen: den Lauf von Beginn an (after=0) aus dem Puffer des Servers zeigen und live
  // weiter folgen. Er fehlt bewusst im nachgespielten Verlauf, damit nichts doppelt erscheint.
  if (S.followedRun === run.run_id) return;
  S.followedRun = run.run_id;
  const turn = claimStream();
  const sessionId = S.session.id;
  setRunning(true);
  await turn.previous;
  if (S.session?.id !== sessionId) return turn.release();
  const controller = new AbortController();
  S.streamController = controller;
  const track = { runId: run.run_id, lastId: 0, completed: false, sessionId, signal: controller.signal, echo: true };
  try {
    const r = await apiFetch(`/agent/sessions/${track.sessionId}/runs/${run.run_id}/events?after=0`,
      { headers: { accept: "text/event-stream", "accept-language": LANG }, signal: track.signal });
    if (r.ok) await readSse(r, track);
    if (!track.completed) await reattach(track);
  } catch (e) {
    if (!track.signal.aborted) addBubble("error", e.message);
  } finally {
    await settleStream(track, turn);
  }
}

function renderRecover(s) {
  const box = $("#recoverBox");
  if (!s.recoverable || S.running) { box?.remove(); return; }
  if (box) return;
  $("#feed").append(el("div", { id: "recoverBox", class: "warnbox recover" },
    el("div", {}, el("b", {}, t("Der letzte Lauf wurde unterbrochen")), t(" (z. B. Neustart oder Core nicht erreichbar). "),
      t("Er wird ab dem letzten Checkpoint fortgesetzt; bereits ausgeführte Core-Schritte werden dank Idempotency-Key nicht doppelt geschrieben.")),
    el("button", { class: "btn small primary", onclick: () => { $("#recoverBox")?.remove(); stream(`/agent/sessions/${S.session.id}/recover`, {}); } }, t("Lauf fortsetzen"))));
  scrollFeed();
}

// ------------------------------------------------------------------ Ereignisse

const H = {
  run_started(d, ctx) {
    if (ctx.echo) inputBubble(d);
    S.activeSteps.clear();
    renderChecklist();
    S.run = { explanationCard: null, qaDraft: null, steps: {}, hadExplanation: false };
    const kind = t(d.reattach ? "Lauf (wieder angehängt)" : d.recover ? "Fortsetzung nach Abbruch" : d.resume ? "Fortsetzung" : "Lauf");
    $("#runState").textContent = t(d.reattach ? "Lauf läuft weiter …" : d.recover ? "Fortsetzung ab letztem Checkpoint …"
      : d.resume ? "Fortsetzung nach Bestätigung …" : "läuft …");
    $("#steps").append(el("li", { class: "run" }, `${kind} ${d.run_id}`));
    if (!d.resume && !d.recover && !d.reattach) S.progressSteps.clear();
    renderProgress();
  },
  step_started(d) {
    if (STEP_STAGE[d.node]) S.activeSteps.set(d.step_id, STEP_STAGE[d.node]);
    renderChecklist();
    const li = el("li", { class: "active", "data-id": d.step_id },
      el("span", { class: "dot" }),
      el("div", {}, el("b", {}, d.label), el("span", { class: `c-tag ${d.component === "llm" ? "llm" : ""}` }, d.component.toUpperCase()), el("div", { class: "sum" }, d.node)),
      el("span", { class: "ms" }, "…"));
    S.run.steps[d.step_id] = li;
    $("#steps").append(li);
    updateProgress(d, "active");
  },
  step_completed(d) {
    S.activeSteps.delete(d.step_id);
    renderChecklist();
    const li = S.run.steps[d.step_id];
    if (li) {
      li.className = "done";
      li.querySelector(".sum").textContent = d.summary || "";
      li.querySelector(".ms").textContent = `${d.duration_ms} ms`;
      if (d.data_ref) {
        const ref = d.data_ref;
        li.querySelector(".sum").append(el("button", { class: "btn small record-ref", onclick: () => openRecord(ref) }, ref.id));
      }
    }
    updateProgress(d, d.node === "profile_blocked" ? "wait" : "done");
  },
  profile(d, ctx) { if (!ctx.restore) renderProfile(d.client || S.client, d.profile, d.validation, true); },
  token(d) {
    if (d.node === "explain") {
      if (!S.run.explanationCard) S.run.explanationCard = explanationCard(null);
      const box = S.run.explanationCard.querySelector(".text");
      box.textContent += d.text; scrollFeed();
    } else {
      if (!S.run.qaDraft) {
        S.run.qaDraft = el("div", { class: "bubble agent draft" },
          el("b", {}, t("KI-Entwurf · wird geprüft")), el("div", { class: "text" }));
        $("#feed").append(S.run.qaDraft);
      }
      S.run.qaDraft.querySelector(".text").textContent += d.text; scrollFeed();
    }
  },
  result(d) {
    const p = d.payload;
    switch (d.type) {
      case "assessment_set":
        S.values.assessments = Object.fromEntries(p.assessments.map((a) => [a.product_id, { ...a, profile_version: p.profile_version }]));
        addCard(matrixCard(p)); break;
      case "recommendation": S.values.recommendation = p; addCard(recommendationCard(p)); break;
      case "explanation":
        S.run.hadExplanation = true;
        if (S.values.recommendation?.id === p.recommendation_id) S.values.recommendation.has_explanation = true;
        explanationCard(p); break;
      case "extraction": addCard(extractionCard(p)); break;
      case "standalone_assessment":
        S.values.standalone_assessment = p;
        if (p.review) setPending(null);
        renderAssessmentCard(p); break;
      case "confirmation":
        if (S.values.recommendation?.id === p.recommendation_id) S.values.recommendation.status = "CONFIRMED";
        setPending(null);
        addCard(confirmationCard(p)); break;
      case "clarification": S.run.options = p.options; break;  // Buttons erscheinen unter der Antwort, nicht davor
      case "answer":
        if (S.run.qaDraft) { S.run.qaDraft.remove(); S.run.qaDraft = null; }
        if (!(S.run.hadExplanation && p.intent === "RECOMMEND")) addBubble("agent", p.text);
        flushOptions();
        break;
    }
    renderChecklist();
  },
  guard(d) {
    const action = t(d.action === "retry" ? "neuer Versuch mit Feedback" : "Vorlage wird verwendet");
    addCard(el("div", { class: "card guard" },
      el("div", { class: "card-head" }, el("h3", {}, t("Ausgabe-Guard hat blockiert (Versuch {n})", { n: d.attempt })), el("span", { class: "tag" }, action)),
      el("ul", {}, d.violations.map((v) => el("li", {}, `${v.guard}${v.product_id ? " · " + v.product_id : ""}: ${v.message}`)))));
    if (S.run.explanationCard) { S.run.explanationCard.remove(); S.run.explanationCard = null; }
    if (S.run.qaDraft) { S.run.qaDraft.remove(); S.run.qaDraft = null; }
  },
  tool(d) {
    const li = el("li", { class: "tool done" }, el("span", { class: "dot" }), el("div", {}, el("b", {}, `Tool: ${d.tool}`), el("div", { class: "sum" }, d.preview)), el("span", { class: "ms" }, ""));
    $("#steps").append(li);
  },
  warning(d) { $("#feed").append(el("div", { class: "warnbox" }, `⚠ ${d.message}`)); scrollFeed(); },
  interrupt(d, ctx) {
    S.lastInterrupt = d;
    hitlMarker(d);
    if (ctx.restore) return;
    setPending(d);
    if (d.kind !== "confirm_assessment") showInterrupt(d);
  },
  run_completed(d, ctx) {
    completeRun(d);
    if (ctx.restore) return;
    refreshAudit().catch(console.warn);
    refreshSessions().catch(console.warn);
  },
  error(d) { addBubble("error", `${d.title}: ${d.detail}`); },
};

// Rückfrage-Buttons (Ergebnis „clarification“) unter die Antwort setzen; kommt keine Antwort, spätestens zum Laufende
function flushOptions() {
  const options = S.run?.options;
  if (!options?.length) return;
  S.run.options = null;
  addCard(el("div", { class: "clarify" }, options.map((o) => el("button", { class: "btn small", onclick: () => clarify(o) }, o.label ?? t(o)))));
}

function completeRun(d) {
  flushOptions();
  S.activeSteps.clear();
  if (!S.replaying && d.status !== "INTERRUPTED") setPending(null);
  renderChecklist();
  const parts = [`${d.status}`, d.audit_seq ? `Audit #${d.audit_seq}` : null].filter(Boolean);
  const line = el("div", { class: "meta-line" }, `— ${parts.join(" · ")} —`);
  if (d.trace_url) line.append(el("a", { href: d.trace_url, target: "_blank", rel: "noopener" }, "Langfuse-Trace ↗"));
  $("#feed").append(line); scrollFeed();
  $("#runState").textContent = d.status === "INTERRUPTED" ? t("wartet auf Bestätigung") : "";
  if (d.status === "FAILED" || d.status === "INTERRUPTED") {
    const state = d.status === "FAILED" ? "failed" : "wait";
    for (const [stepId, li] of Object.entries(S.run.steps)) {
      if (!li.classList.contains("active")) continue;
      li.className = state;
      li.querySelector(".ms").textContent = PROGRESS_STATUS[state];
      const step = S.progressSteps.get(stepId);
      if (step) step.state = state;
    }
    renderProgress();
  }
}

// ctx.echo: Eingabe des Beraters aus run_started zeigen (Wiederanhängen, Verlauf). ctx.restore: Verlauf nachspielen –
// keine Dialoge, keine Statusabfragen; den gültigen Stand setzt danach der Checkpoint (renderState).
function handle(event, data, ctx = {}) {
  try { Flow.event(event, data); } catch (e) { console.error("LangGraph-Ansicht", event, e); }
  try { (H[event] || (() => {}))(data, ctx); } catch (e) { console.error(event, data, e); }
}

// ------------------------------------------------------------------ Feed

function scrollFeed() { const f = $("#feed"); f.scrollTop = f.scrollHeight; }
function addBubble(kind, text) {
  const b = el("div", { class: `bubble ${kind}` }, kind === "agent" ? richText(text) : text);
  $("#feed").append(b); scrollFeed(); return b;
}

// Antworten des Q&A-Agenten enthalten einfaches Markdown (fett, Listen, Überschriften, Tabellen). Als Text-, <strong>-
// und Tabellenknoten aufbauen – nie als HTML, die Antwort bleibt unvertrauenswürdige Modellausgabe.
const MD_ROW = /^\s*\|.*\|\s*$/;
const MD_RULE = /^(?=.*\|)\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
function inlineText(target, line) {
  const parts = line.split("**");
  const balanced = parts.length % 2 === 1;
  parts.forEach((part, j) => {
    if (!part) return;
    if (j % 2 === 0) target.append(part);
    else if (balanced || j < parts.length - 1) target.append(el("strong", {}, part));
    else target.append(`**${part}`);
  });
  return target;
}
function mdTable(rows) {
  const cells = (line) => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
  const [head, ...body] = rows.map(cells);
  return el("table", { class: "md-table" },
    el("thead", {}, el("tr", {}, head.map((c) => inlineText(el("th"), c)))),
    el("tbody", {}, body.map((r) => el("tr", {}, head.map((_, k) => inlineText(el("td"), r[k] ?? ""))))));
}
function richText(text) {
  const frag = document.createDocumentFragment();
  const lines = String(text ?? "").split("\n");
  let first = true;
  for (let i = 0; i < lines.length; i++) {
    if (MD_ROW.test(lines[i]) && MD_RULE.test(lines[i + 1] ?? "")) {
      const rows = [lines[i]];
      for (i += 2; i < lines.length && MD_ROW.test(lines[i]); i++) rows.push(lines[i]);
      if (frag.lastChild?.nodeType === Node.TEXT_NODE && frag.lastChild.data === "\n") frag.lastChild.remove();
      frag.append(mdTable(rows));
      while (i < lines.length && !lines[i].trim()) i++;  // Leerzeilen um die Tabelle übernimmt der Abstand im CSS
      i--; first = true;
      continue;
    }
    if (!first) frag.append("\n");
    first = false;
    let line = lines[i];
    const heading = line.match(/^#{1,4}\s+(.*)$/);
    if (heading) { frag.append(el("strong", {}, heading[1])); continue; }
    const bullet = line.match(/^(\s*)[-*]\s+(.*)$/);
    if (bullet) { frag.append(`${bullet[1]}• `); line = bullet[2]; }
    inlineText(frag, line);
  }
  return frag;
}
// Kundenname aus dem Core: die Standardbezeichnung „Kunde 1024“ folgt der Sprache, eigene Namen bleiben
const clientLabel = (c) => (!c.label || c.label === `Kunde ${c.client_id}` ? t("Kunde {id}", { id: c.client_id }) : c.label);
function addCard(node) { const w = el("div", { class: "result" }, node); $("#feed").append(w); scrollFeed(); return w; }

const DECISION_TEXT = {
  confirm_profile: { APPROVE: "Entscheidungen zur Notiz übernommen", CANCEL: "Profilaktualisierung abgebrochen" },
  confirm_selection: { APPROVE: "Auswahl bestätigt", EDIT: "Auswahl geändert und bestätigt", REJECT: "Auswahl verworfen" },
  confirm_assessment: { APPROVE: "Prüfergebnis bestätigt", CANCEL: "Prüfung ohne Bestätigung beendet" },
};
const HITL_TEXT = {
  confirm_profile: "Profiländerungen aus der Notiz warten auf Ihre Entscheidung",
  confirm_selection: "Die Auswahl wartet auf Ihre Bestätigung",
  confirm_assessment: "Das Prüfergebnis wartet auf Ihre Bestätigung",
};
const decisionText = (kind, decision) => t(DECISION_TEXT[kind]?.[decision] || "Entscheidung übermittelt");

function noteBubble(note) {
  const b = el("div", { class: "bubble advisor note" },
    el("div", {}, el("span", { class: "clip", "aria-hidden": "true" }, "📎"), ` ${t("Gesprächsnotiz")} · `,
      t("{n} Zeichen", { n: Number(note.chars || 0).toLocaleString(LOCALE) })),
    note.preview ? el("div", { class: "note-preview" }, `${note.preview}${note.chars > note.preview.length ? " …" : ""}`) : null);
  $("#feed").append(b); scrollFeed();
  return b;
}

// Eingabe des Beraters aus dem Ereignis run_started – beim Nachspielen des Verlaufs und beim Wiederanhängen.
function inputBubble(d) {
  const input = d.input || {};
  if (d.recover) return;
  if (d.resume) { addBubble("advisor", decisionText(S.lastInterrupt?.kind, input.decision?.decision)); return; }
  if (input.attachment) noteBubble(input.attachment);
  else if (input.message) addBubble("advisor", input.message);
}

function hitlMarker(d) {
  const open = el("button", { class: "btn small", onclick: () => { if (S.pending?.interrupt_id === d.interrupt_id) showInterrupt(S.pending); } }, t("Öffnen"));
  $("#feed").append(el("div", { class: "hitl-marker", "data-interrupt": d.interrupt_id },
    el("span", { class: "badge-hitl" }, "Human-in-the-Loop"), el("span", { class: "hitl-text" }, t(HITL_TEXT[d.kind] || "Bestätigung erforderlich")), open));
  markHitl();
  scrollFeed();
}

function markHitl() {
  document.querySelectorAll(".hitl-marker").forEach((m) => m.classList.toggle("open", m.dataset.interrupt === S.pending?.interrupt_id));
}

function matrixCard(p) {
  const items = p.assessments;
  const rules = items[0]?.criteria.map((c) => [c.rule_id, c.criterion]) || [];
  return el("div", { class: "card" },
    el("div", { class: "card-head" }, el("h3", {}, t("Eignungsmatrix (F02)")), el("span", { class: "tag" },
      t("Profil v{version} · Betrag {amount} · regelbasiert, ohne LLM", { version: p.profile_version, amount: fmtEur(p.amount_eur) }))),
    el("div", { class: "table-scroll" }, el("table", { class: "matrix" },
      el("thead", {}, el("tr", {}, el("th", {}, t("Kriterium")), items.map((a) => el("th", {}, a.product_name, el("br"), el("span", { class: `status-badge ${a.status}` }, STATUS_TEXT[a.status]))))),
      el("tbody", {}, rules.map(([rid, name]) => el("tr", {},
        el("td", { title: RULE_HINT[rid] || null }, el("span", { class: "rid" }, rid), name),
        items.map((a) => {
          const c = a.criteria.find((x) => x.rule_id === rid);
          const icon = { PASS: "✓", FAIL: "✗", UNKNOWN: "?" }[c.outcome];
          return el("td", {}, el("span", { class: `cell ${c.outcome}`, title: `${c.detail}\n${c.reference}` }, el("span", { class: "ic" }, icon), el("span", { class: "d" }, c.detail)));
        })))))));
}

function renderAssessmentCard(p) {
  const a = p.assessment;
  const criteria = a.criteria.filter((c) => c.rule_id === "R-01" || c.rule_id === "R-02" || c.outcome !== "PASS");
  const outcome = { PASS: t("Erfüllt"), FAIL: t("Nicht erfüllt"), UNKNOWN: t("Offen") };
  const card = el("article", { class: "card assessment-case", "data-assessment": a.id },
    el("div", { class: "card-head" }, el("h3", {}, t("Geeignetheitsprüfung")),
      el("span", { class: `status-badge ${a.status}` }, STATUS_TEXT[a.status])),
    el("dl", { class: "facts" }, el("dt", {}, t("Anlagebetrag")), el("dd", {}, fmtEur(a.amount_eur)),
      el("dt", {}, t("Anlagehorizont")), el("dd", {}, p.horizon_years == null ? "–" : t("{n} Jahre", { n: p.horizon_years })),
      el("dt", {}, t("Risikoprofil")), el("dd", {}, p.risk_profile === "C" ? t("Moderat (C)") : p.risk_profile ?? "–"),
      el("dt", {}, t("Produkt")), el("dd", {}, a.product_name)),
    el("h4", {}, t("Quellen recherchieren")),
    el("ul", {}, p.sources.map((s) => el("li", {}, el("details", {},
      el("summary", {}, `${s.source} · ${s.locator}`), el("p", {}, s.text))))),
    el("h4", {}, t("Regeln prüfen")),
    el("ul", { class: "assessment-checks" }, criteria.map((c) => el("li", { class: c.outcome },
      el("strong", {}, `${c.rule_id} · ${c.criterion}`), ` · ${outcome[c.outcome]} · ${c.detail}`,
      el("small", {}, c.reference)))),
    el("details", {}, el("summary", {}, t("Alle Regeln ansehen")), matrixCard({ ...a, assessments: [a] })),
    el("h4", {}, t("Prüfergebnis erklären"), docTag()), el("p", {}, p.explanation),
    el("small", { class: "muted" }, p.model === "Vorlage" ? t("Regelbasierte Vorlage") : t("Erläuterung mit {model} priorisiert", { model: p.model })),
    el("div", { class: "assessment-review" }, p.review
      ? el("span", { class: "status-badge CONFIRMED" }, t("Prüfung bestätigt · {advisor}", { advisor: p.review.advisor_id }))
      : el("button", { class: "btn primary assessment-review-button", onclick: () => { if (S.pending?.kind === "confirm_assessment") showInterrupt(S.pending); } },
          t("Prüfergebnis prüfen"))));
  // Je Prüfung eine Karte: die Bestätigung aktualisiert ihre Karte, eine neue Prüfung bekommt eine neue.
  const existing = document.querySelector(`.assessment-case[data-assessment="${CSS.escape(a.id)}"]`);
  if (existing) existing.replaceWith(card); else addCard(card);
  updateControls();
}

function recommendationCard(r) {
  const card = el("div", { class: "card" },
    el("div", { class: "card-head" }, el("h3", {}, t("Empfehlung (F03)")), el("span", { class: "tag" }, t("nur SUITABLE · Fit-Score ohne Provisionen · {id}", { id: r.id }))));
  if (!r.candidates.length) card.append(el("div", { class: "muted" }, t("Kein Produkt geeignet – keine Empfehlung (DelVO 2017/565 Art. 54 Abs. 10).")));
  for (const c of r.candidates) {
    const f = c.fit;
    card.append(el("div", { class: "cand" },
      el("span", { class: "rank" }, c.rank),
      el("div", {}, el("b", {}, c.product_name), el("div", { class: "parts" },
        t("ESG {esg} · Risiko {risk} · Kosten {cost} · Themen {themes}", { esg: fmtNum(f.esg), risk: fmtNum(f.risk), cost: fmtNum(f.cost), themes: fmtNum(f.themes) }))),
      el("div", {}, el("div", { class: "fitnum" }, `Fit ${fmtNum(f.total, 3)}`), el("div", { class: "fitbar" }, el("div", { style: `width:${Math.round(f.total * 100)}%` })))));
  }
  for (const e of r.excluded) card.append(el("div", { class: "excl" }, el("b", {}, `✗ ${e.product_name}`), ` – ${e.rules.join("; ")}`));
  for (const e of r.review_required) card.append(el("div", { class: "excl review" }, el("b", {}, `? ${e.product_name}`), ` – ${e.reason}`));
  return card;
}

function explanationCard(p) {
  let card = S.run?.explanationCard;
  if (!card) {
    card = el("div", { class: "card explanation streaming" },
      el("div", { class: "card-head" }, el("h3", {}, t("Begründung"), docTag()), el("span", { class: "label" }, t("Entwurf · wird geprüft (G-01…G-05)"))),
      el("div", { class: "text" }));
    addCard(card);
    if (S.run) S.run.explanationCard = card;
  }
  if (p) {
    const tpl = p.generated_by?.model === "template";
    card.classList.remove("streaming");
    card.querySelector(".card-head").replaceChildren(
      el("h3", {}, t("Begründung"), docTag()),
      el("span", { class: `label ${tpl ? "tpl" : ""}` }, tpl ? t("Vorlage · {reason}", { reason: t(p.generated_by?.reason || "deterministisch") })
        : `${t(p.label)} · ${p.generated_by?.model}`));
    card.querySelector(".text").textContent = p.text;
    if (S.run) S.run.explanationCard = null;
  }
  scrollFeed();
  return card;
}

function extractionCard(x) {
  return el("div", { class: "card" },
    el("div", { class: "card-head" }, el("h3", {}, t("Notizauswertung (F01)")), el("span", { class: "tag" },
      t("{model} · Basis Profil v{version}", { model: x.extracted_by?.model || "", version: x.base_version }))),
    el("div", { class: "table-scroll" }, el("table", { class: "changes" },
      el("thead", {}, el("tr", {}, ["Feld", "Profil", "Notiz", "Beleg", "Status"].map((h) => el("th", {}, t(h))))),
      el("tbody", {}, x.changes.map((c) => el("tr", {},
        el("td", {}, c.label), el("td", {}, showField(c.field, c.current_value)), el("td", {}, showField(c.field, c.proposed_value)),
        el("td", {}, el("span", { class: "quote" }, c.evidence_quote), c.paragraph ? ` (¶${c.paragraph})` : ""),
        el("td", {}, el("span", { class: `status-badge ${c.status}` }, c.status), el("div", { class: "muted" }, c.reason))))))),
    x.not_mentioned?.length ? el("div", { class: "muted" }, t("Nicht erwähnt: {fields}", { fields: x.not_mentioned.join(", ") })) : null);
}

function confirmationCard(c) {
  return el("div", { class: "card" },
    el("div", { class: "card-head" }, el("h3", {}, t("Auswahl bestätigt")), el("span", { class: "status-badge CONFIRMED" }, "CONFIRMED")),
    el("div", {}, c.selections.map((s) => el("div", {},
      t("✓ {product}: {amount} – Nachprüfung {id}", { product: s.product_name, amount: fmtEur(s.amount_eur), id: s.assessment_id })))),
    el("div", { class: "excl" }, el("b", { style: "color:var(--ok)" }, t("R-03P Portfolio: ")), c.portfolio_check.detail),
    el("div", { class: "muted" }, t("Berater {advisor} · {when}", { advisor: c.advisor_id, when: new Date(c.confirmed_at).toLocaleString(LOCALE) })));
}

function showField(field, v) {
  if (v == null || v === "") return "–";
  const n = Number(v);
  if (field === "planned_amount_eur" && !isNaN(n)) return fmtEur(n);
  if (field === "sustainability_min_share_pct" && !isNaN(n)) return `${fmtNum(n, 0)} %`;
  if (field === "horizon_years") return t("{n} J.", { n: v });
  return show(v);
}
function show(v) {
  if (v == null) return "–";
  if (Array.isArray(v)) return v.join(", ");
  if (typeof v === "object") return Object.entries(v).map(([k, x]) => `${k}: ${x === true ? t("ja") : x === false ? t("nein") : x}`).join(", ");
  return String(v);
}

// ------------------------------------------------------------------ Profil

function renderProfile(client, p, v, flash) {
  S.client = client || S.client;
  S.profile = p;
  S.validation = v;
  const pref = p.sustainability_pref;
  const card = $("#profileCard");
  const known = Object.entries(p.knowledge || {}).filter(([, hasKnowledge]) => hasKnowledge);
  const confirmed = p.confirmed_at ? new Date(p.confirmed_at).toLocaleDateString(LOCALE) : "–";
  card.replaceChildren(...[
    el("div", { class: "who" }, el("b", {}, clientLabel(S.client || { client_id: p.client_id })),
      el("button", { id: "editProfileBtn", class: "btn small", disabled: S.running || Boolean(S.pending), onclick: openProfileEditor }, t("Bearbeiten"))),
    profileIssues(v),
    el("dl", { class: "facts" },
      el("dt", {}, t("Risikoklasse")), el("dd", {}, p.risk_class ?? "–"),
      el("dt", {}, t("Anlagehorizont")), el("dd", {}, p.horizon_years != null ? t("{n} Jahre", { n: p.horizon_years }) : "–"),
      el("dt", {}, t("Verlusttragfähigkeit")), el("dd", {}, fmtEur(p.loss_capacity_eur)),
      el("dt", {}, t("Nachhaltigkeit")), el("dd", {}, pref?.has_preference ? t("mind. {pct} % nachhaltig", { pct: pref.min_share_pct }) : t("keine Präferenz")),
      el("dt", { title: t("Gilt für diese Beratung (R-03), ändern unter „Bearbeiten“") }, t("Anlagebetrag")),
      S.session?.planned_amount_eur == null
        ? el("dd", { id: "amountValue", class: "missing", title: t("R-03 braucht den Betrag: unter „Bearbeiten“ erfassen") }, t("offen"))
        : el("dd", { id: "amountValue" }, fmtEur(S.session.planned_amount_eur))),
    el("div", { class: "facts-group", title: RULE_HINT["R-05"] }, t("Abgleich mit dem Zielmarkt (R-04, R-05)")),
    el("dl", { class: "facts" },
      el("dt", {}, t("Kundengattung")), el("dd", {}, p.client_category ?? "–"),
      el("dt", {}, t("Kenntnisstufe")), el("dd", {}, p.knowledge_level ?? "–"),
      el("dt", {}, t("Anlageziele")), el("dd", {}, (p.objectives || []).join(", ") || "–"),
      el("dt", {}, t("Kenntnisse")), el("dd", {}, known.length
        ? el("div", { class: "kchips" }, known.map(([key]) => el("span", { class: "kchip" }, key))) : "–")),
    el("div", { class: "profile-meta" }, t("Profil v{version} · bestätigt am {date} · {source}",
      { version: p.version, date: confirmed, source: t(p.source === "CRM" ? "aus dem CRM" : "vom Berater") })),
  ].filter(Boolean));
  if (flash) { card.classList.remove("flash"); void card.offsetWidth; card.classList.add("flash"); }
  renderChecklist();
}

// Validierungsbefunde (V-01…V-04) direkt am Profil: Der Berater sieht vor der ersten Frage, was zu klären ist.
function profileIssues(v) {
  const issues = (v?.findings || []).filter((f) => f.severity !== "OK");
  if (!issues.length) return null;
  const blocking = issues.some((f) => f.severity === "ERROR");
  return el("div", { class: `profile-issues ${blocking ? "error" : "warn"}`, role: "status" },
    el("b", {}, t(blocking ? "Vor Prüfung und Empfehlung klären" : "Hinweis zum Profil")),
    el("ul", {}, issues.map((f) => el("li", {}, el("span", { class: "rid" }, f.check_id), ` ${f.name}: ${f.message}`))),
    el("button", { type: "button", class: "btn small profile-action", disabled: !canSend(), onclick: openProfileEditor },
      t("Mit Kunde prüfen …")));
}

function renderChecklist() {
  const { profile, validation, values } = S;
  if (!profile || !validation || S.replaying) return;
  const pending = S.pending?.kind;
  const valid = validation.status !== "INVALID";
  const assessments = Object.values(values.assessments || {}).filter((a) => a.profile_version === profile.version);
  const recommendation = values.recommendation?.profile_version === profile.version ? values.recommendation : null;
  const standalone = values.standalone_assessment?.assessment?.profile_version === profile.version ? values.standalone_assessment : null;
  const rows = [
    ["profile", "Profilprüfung", valid && pending !== "confirm_profile",
      pending === "confirm_profile" ? "Profiländerungen offen" : valid ? "Gültig" : "Klärung nötig"],
    ["assessment", "Geeignetheit", valid && (assessments.length > 0 || Boolean(standalone)),
      valid && (assessments.length || standalone) ? t("{n} geprüft", { n: assessments.length || 1 }) : "Offen"],
    ["recommendation", "Empfehlung", valid && Boolean(recommendation?.has_explanation),
      valid && recommendation?.has_explanation ? recommendation.candidates.length ? "Erstellt" : "Keine passenden Produkte" : "Offen",
      valid && Boolean(recommendation?.has_explanation) && !recommendation.candidates.length],
    ["confirmation", "Beraterbestätigung", valid && (recommendation?.status === "CONFIRMED" || Boolean(standalone?.review)),
      pending === "confirm_selection" ? "Auswahl offen" : pending === "confirm_assessment" ? "Prüfung offen" :
        standalone?.review ? "Prüfung bestätigt" : valid && recommendation?.status === "CONFIRMED" ? "Auswahl bestätigt" : "Offen"],
  ];
  const active = new Set(S.activeSteps.values());
  // warn: Schritt abgeschlossen, Ergebnis verlangt aber Aufmerksamkeit (z. B. kein geeignetes Produkt)
  $("#checklist").replaceChildren(...rows.map(([stage, label, done, text, warn = false]) => {
    const state = active.has(stage) ? "active" : done && warn ? "warn" : done ? "done" : "pending";
    return el("li", { "data-stage": stage, "data-state": state }, el("span", {}, t(label)),
      el("span", { class: `check-status ${state}` }, el("span", { class: "check-icon", "aria-hidden": "true" },
        { done: "✓", warn: "!", pending: "○", active: "" }[state]), t(state === "active" ? "Läuft" : text)));
  }));
  renderSuggestions();
}

// ------------------------------------------------------------------ Vorschläge je Beratungsstand

// Klick sendet die Frage (text), füllt das Eingabefeld (fill) oder öffnet einen Dialog (action).
function suggestions() {
  if (!S.session || !S.profile) return [];
  const version = S.profile.version;
  const v = S.values || {};
  const rec = v.recommendation?.profile_version === version ? v.recommendation : null;
  const assessed = Object.values(v.assessments || {}).filter((a) => a.profile_version === version);
  const single = v.standalone_assessment?.assessment?.profile_version === version ? v.standalone_assessment.assessment : null;
  const riskQuestion = { text: t("Was bedeutet Risikoklasse {rc}?", { rc: S.profile.risk_class || "C" }) };
  const assess = { label: `${ASSESS_PROMPT}…`, fill: ASSESS_PROMPT, hint: t("Text ins Eingabefeld übernehmen und Produktnamen ergänzen") };
  if (S.validation?.status === "INVALID") {
    return [{ label: t("Kundenprofil prüfen …"), action: openProfileEditor }, { text: RULES_PROMPT }, riskQuestion];
  }
  if (rec?.candidates.length && rec.status !== "CONFIRMED") {
    const [first, second] = rec.candidates;
    const unsuitable = assessed.find((a) => a.status === "NOT_SUITABLE");
    return [
      second ? { text: t("Vergleiche {a} und {b}.", { a: first.product_name, b: second.product_name }) }
        : { text: t("Warum ist {product} geeignet?", { product: first.product_name }) },
      unsuitable ? { text: t("Warum ist {product} nicht geeignet?", { product: unsuitable.product_name }) } : null,
      { label: t("Auswahl erfassen …"), fill: selectionDraft(rec), hint: t("Text ins Eingabefeld übernehmen und Beträge anpassen") },
      assess,
      { text: RULES_PROMPT },
    ].filter(Boolean);
  }
  if (single) {
    const why = t({ SUITABLE: "Warum ist {product} geeignet?", NOT_SUITABLE: "Warum ist {product} nicht geeignet?",
      REVIEW_REQUIRED: "Warum muss {product} manuell geprüft werden?" }[single.status], { product: single.product_name });
    return [{ text: why }, { text: RECOMMEND_PROMPT }, assess, { text: RULES_PROMPT }];
  }
  return [{ text: RECOMMEND_PROMPT }, { text: RULES_PROMPT }, assess, riskQuestion];
}

// Beträge trägt der Berater selbst ein; der Vorschlag teilt nur den Planbetrag als Platzhalter auf.
function selectionDraft(rec) {
  const picks = rec.candidates.slice(0, 2);
  const plan = Number(S.session?.planned_amount_eur) || 0;
  const share = plan ? Math.floor(plan / picks.length / 1000) * 1000 : 0;
  return picks.map((c) => t("{amount} € in {product}", { amount: share ? share.toLocaleString(LOCALE) : "…", product: c.product_name })).join(", ");
}

let suggestionKey = "";
function renderSuggestions() {
  const items = suggestions();
  const key = JSON.stringify(items.map((i) => i.text || i.label));
  if (key !== suggestionKey) {
    suggestionKey = key;
    $("#quick").replaceChildren(...items.map((item) => el("button", {
      type: "button", class: item.text ? null : "aside", title: item.hint ?? null,
      onclick: () => {
        if (item.action) return item.action();
        if (item.text) return send(item.text);
        fillInput(item.fill);
      },
    }, item.text || item.label)));
  }
  updateControls();
}

// Vorschlag ins Eingabefeld: bei einer Auswahl den ersten Betrag markieren („25.000 €“ bzw. „€25,000“), sonst Cursor
// ans Ende (Produktname ergänzen)
function fillInput(text) {
  const input = $("#chatInput");
  input.value = text;
  input.focus();
  const amount = text.match(/^(€?)([\d.,…]+)/);
  if (amount) input.setSelectionRange(amount[1].length, amount[0].length);
  else input.setSelectionRange(text.length, text.length);
}

// ------------------------------------------------------------------ HITL

function closeModal() {
  if ($("#modal").dataset.locked) return;  // Zugangsdialog: bleibt bis zum Neuladen
  $("#modal").classList.add("hidden"); $("#modalCard").replaceChildren();
}

function setPending(interrupt) {
  S.pending = interrupt;
  $("#pendingBtn").classList.toggle("hidden", !interrupt);
  markHitl();
  updateControls();
  renderChecklist();
}

let profileOptionsRequest = null;
function profileOptions() {  // Vokabular aus dem Core: dieselben Werte, gegen die R-04/R-05 prüfen
  profileOptionsRequest ??= api("/agent/profile/options").catch((e) => { profileOptionsRequest = null; throw e; });
  return profileOptionsRequest;
}

async function openProfileEditor() {
  const sessionId = S.session?.id;
  const p = S.profile;
  if (!sessionId || !p || S.running || S.pending) return;
  const error = el("p", { role: "alert" });
  const cancel = el("button", { type: "button", class: "btn", onclick: closeModal }, t("Schließen"));
  $("#modalCard").replaceChildren(el("h3", {}, t("Kundenprofil bearbeiten")), error, cancel);
  $("#modal").classList.remove("hidden");
  let conflicts, options;
  try {
    [conflicts, options] = await Promise.all([api(`/agent/sessions/${sessionId}/profile/conflicts`), profileOptions()]);
  } catch (e) {
    error.textContent = e.message;
    return;
  }
  if (S.session?.id !== sessionId || !error.isConnected) return;
  const choice = (values, current) => {
    const select = el("select", {}, ["", ...values].map((key) => el("option", { value: key }, key || "–")));
    select.value = values.includes(current) ? current : "";
    return select;
  };
  const risk = choice(options.risk_classes, p.risk_class);
  const horizon = el("input", { type: "number", min: 1, max: 40, value: p.horizon_years });
  const loss = el("input", { type: "number", min: 0, step: "0.01", value: p.loss_capacity_eur });
  const minimum = el("input", { type: "number", min: 0, max: 100, step: "0.01", value: p.sustainability_pref?.min_share_pct });
  const category = choice(options.client_categories, p.client_category);
  const level = choice(options.knowledge_levels, p.knowledge_level);
  const objectives = options.objectives.map((key) => [key, el("input", { type: "checkbox", checked: (p.objectives || []).includes(key) })]);
  const foreign = (p.objectives || []).filter((key) => !options.objectives.includes(key));
  const recorded = p.knowledge || {};
  // Nicht erfasste Kategorien bleiben offen (R-04 → Prüfung erforderlich), solange der Berater sie nicht ankreuzt.
  const knowledge = options.knowledge_categories.map((key) => [key, el("input", { type: "checkbox", checked: recorded[key] === true }), key in recorded]);
  const reviews = conflicts.map((item) => [item, el("input", { type: "checkbox" })]);
  // Der Anlagebetrag gehört zur Beratung, nicht zum Profil: Ändert sich nur er, entsteht keine neue Profilversion.
  let amountBefore = S.session?.planned_amount_eur ?? null;
  const amount = el("input", { type: "number", min: "0.01", step: "0.01", placeholder: t("offen"), value: amountBefore ?? "" });
  const amountValue = () => amount.value === "" ? null : Number(amount.value);
  const amountChanged = () => amountValue() !== (amountBefore == null ? null : Number(amountBefore));
  let profileTouched = false;
  const save = el("button", { type: "submit", class: "btn primary" }, t("Profil speichern"));
  const label = () => { save.textContent = t(amountChanged() && !profileTouched ? "Anlagebetrag übernehmen" : "Profil speichern"); };
  amount.addEventListener("input", label);
  const checks = (label, items) => el("div", { class: "edit-group", role: "group", "aria-label": label },
    el("span", { class: "edit-label" }, label),
    items.map(([key, control, known = true]) => el("label", { class: known ? "check" : "check unknown", title: known ? null : t("bisher nicht erfasst") }, control, key)));
  const profilePart = el("div", {},
    el("p", { class: "why" }, t("Speichern legt eine neue Profilversion an und bestätigt die Angaben mit heutigem Datum (V-02). "
      + "Die Angaben geben die Situation des Kunden wieder. Sie werden nicht an ein Produkt angepasst.")),
    el("div", { class: "edit-fields" },
      el("label", {}, t("Risikoklasse"), risk), el("label", {}, t("Anlagehorizont (Jahre)"), horizon),
      el("label", {}, t("Verlusttragfähigkeit (€)"), loss), el("label", {}, t("Nachhaltigkeit (%)"), minimum)),
    el("fieldset", { class: "edit-target" }, el("legend", {}, t("Abgleich mit dem Zielmarkt (R-04, R-05)")),
      el("p", { class: "hint" }, t("Den Zielmarkt legt der Emittent je Produkt fest (EMT). Abgeglichen werden diese Angaben des Kunden.")),
      el("div", { class: "edit-fields" }, el("label", {}, t("Kundengattung"), category), el("label", {}, t("Kenntnisstufe"), level)),
      checks(t("Anlageziele"), objectives),
      foreign.length ? el("p", { class: "hint" }, t("Nicht im Zielmarkt-Vokabular, wird beim Speichern entfernt: {items}", { items: foreign.join(", ") })) : null,
      checks(t("Kenntnisse und Erfahrungen"), knowledge)),
    reviews.length ? el("fieldset", { class: "edit-conflicts" }, el("legend", {}, t("Offene Angaben klären")),
      reviews.map(([item, control]) => el("div", {},
        item.changes.map((ch) => el("div", {}, el("strong", {}, ch.label), `: ${ch.proposed_value} · „${ch.evidence}“`)),
        el("label", {}, control, t("Mit dem Kunden geklärt. Die gespeicherten Angaben gelten für diese Notiz."))))) : null);
  for (const type of ["input", "change"]) profilePart.addEventListener(type, () => { profileTouched = true; label(); });
  const form = el("form", {},
    el("fieldset", { class: "edit-amount" }, el("legend", {}, t("Diese Beratung")),
      el("label", {}, t("Anlagebetrag (€)"), amount),
      el("p", { class: "hint" }, t("Grundlage für R-03 (Verlusttragfähigkeit). Gilt nur für diese Sitzung und legt keine neue Profilversion an."))),
    profilePart, error, el("div", { class: "foot" }, cancel, save));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!amount.reportValidity()) return;
    error.textContent = "";
    save.disabled = true;
    const onlyAmount = amountChanged() && !profileTouched;
    try {
      if (amountChanged()) {
        const res = await api(`/agent/sessions/${sessionId}`, { method: "PATCH", body: JSON.stringify({ planned_amount_eur: amountValue() }) });
        if (S.session?.id !== sessionId) return;
        announceAmount(amountBefore, res.session.planned_amount_eur);
        S.session = res.session;
        amountBefore = res.session.planned_amount_eur ?? null;  // ein zweiter Klick nach einem Profilfehler ändert ihn nicht erneut
        label();
        refreshSessions().catch(console.warn);
      }
      if (onlyAmount) {
        stateRequest++;
        closeModal();
        renderProfile(S.client, S.profile, S.validation, true);
        refreshAudit().catch(console.warn);
        return;
      }
    } catch (e) {
      error.textContent = e.message;
      save.disabled = false;
      return;
    }
    const body = { base_version: p.version, client_category: category.value || null, risk_class: risk.value || null,
      horizon_years: horizon.value || null, loss_capacity_eur: loss.value || null, sustainability_min_pct: minimum.value || null,
      objectives: objectives.filter(([, control]) => control.checked).map(([key]) => key),
      knowledge_level: level.value || null,
      knowledge: Object.fromEntries(knowledge.filter(([, control, known]) => known || control.checked).map(([key, control]) => [key, control.checked])),
      reviewed_extractions: reviews.filter(([, control]) => control.checked).map(([item]) => item.id) };
    try {
      const updated = await api(`/agent/sessions/${sessionId}/profile`, { method: "PATCH", body: JSON.stringify(body) });
      if (S.session?.id !== sessionId) return;
      stateRequest++;
      closeModal();
      if (updated.profile.version !== p.version) {
        // Alte Chattexte bleiben als Verlauf sichtbar, die zugehörigen Ergebnis-Karten werden zurückgezogen.
        $("#feed").querySelectorAll(".result").forEach((card) => card.remove());
        S.values = {};
        addBubble("agent", t("Das Kundenprofil wurde aktualisiert (v{version}). "
          + "Bisherige Prüfungen gelten nicht mehr. Starten Sie bei Bedarf eine neue Eignungsprüfung.", { version: updated.profile.version }));
      }
      renderProfile(updated.client, updated.profile, updated.validation, true);
      refreshAudit().catch(console.warn);
    } catch (e) {
      error.textContent = e.message;
    } finally { save.disabled = false; }
  });

  // Ergebnisse zum alten Betrag zurückziehen – wie nach einer Profiländerung; der Verlauf bleibt sichtbar.
  function announceAmount(before, after) {
    $("#feed").querySelectorAll(".result").forEach((card) => card.remove());
    S.values = {};
    const text = (v) => v == null ? t("offen") : fmtEur(v);
    addBubble("agent", t("Der Anlagebetrag dieser Beratung ist jetzt {after} (vorher {before}). "
      + "Prüfungen und Empfehlungen zum alten Betrag gelten nicht mehr; sie werden mit der nächsten Anfrage neu erstellt.",
    { after: text(after), before: text(before) }));
  }
  $("#modalCard").replaceChildren(el("h3", {}, t("Kundenprofil bearbeiten")), form);
  risk.focus();
}

async function openRecord(ref) {
  const sessionId = S.session?.id;
  if (!sessionId) return;
  let content;
  try {
    const record = await api(`/agent/sessions/${sessionId}/records/${encodeURIComponent(ref.type)}/${encodeURIComponent(ref.id)}`);
    content = el("pre", { class: "record-data" }, JSON.stringify(record, null, 2));
  } catch (e) {
    content = el("p", { role: "alert" }, e.message);
  }
  if (sessionId !== S.session?.id || !$("#modal").classList.contains("hidden")) return;
  const close = el("button", { class: "btn", onclick: closeModal }, t("Schließen"));
  $("#modalCard").replaceChildren(el("h3", {}, ref.id), content, close);
  $("#modal").classList.remove("hidden");
  close.focus();
}

function showInterrupt(d) {
  if (d.kind === "confirm_selection") openSelectionModal(d);
  if (d.kind === "confirm_profile") openProfileModal(d);
  if (d.kind === "confirm_assessment") {
    const submit = (decision) => {
      closeModal(); addBubble("advisor", decisionText(d.kind, decision));
      stream(`/agent/sessions/${S.session.id}/resume`, { decision, interrupt_id: d.interrupt_id });
    };
    $("#modalCard").replaceChildren(el("h3", {}, t("Prüfergebnis bestätigen")),
      el("p", {}, t("{product}: {status}. Die Bestätigung dokumentiert die Prüfung.", { product: d.product_name, status: STATUS_TEXT[d.status] })),
      el("div", { class: "foot" }, el("button", { class: "btn", onclick: closeModal }, t("Später")),
        el("button", { class: "btn", onclick: () => submit("CANCEL") }, t("Ohne Bestätigung beenden")),
        el("button", { class: "btn primary", onclick: () => submit("APPROVE") }, t("Bestätigen"))));
    $("#modal").classList.remove("hidden");
  }
}

function openSelectionModal(d) {
  const rows = d.selections.map((s) => ({ ...s, input: el("input", { type: "number", step: "1000", value: s.amount_eur }) }));
  const sum = el("b", {});
  const budgetWarning = el("div", { class: "warnbox hidden", role: "status" });
  const updateSum = () => {
    const total = rows.reduce((a, row) => a + Number(row.input.value || 0), 0);
    sum.textContent = fmtEur(total);
    const plan = d.checks.planned_amount_eur;
    budgetWarning.classList.toggle("hidden", plan == null || total <= plan);
    budgetWarning.textContent = t("Die Auswahl übersteigt den Planbetrag um {amount}. Die Portfolioprüfung folgt nach der Bestätigung.", { amount: fmtEur(total - plan) });
  };
  rows.forEach((r) => r.input.addEventListener("input", updateSum)); updateSum();
  const submit = (decision) => {
    const edited = rows.some((r) => Number(r.input.value) !== Number(r.amount_eur));
    const body = decision === "REJECT" ? { decision } : edited
      ? { decision: "EDIT", selections: rows.map((r) => ({ product_id: r.product_id, amount_eur: Number(r.input.value) })) }
      : { decision: "APPROVE" };
    closeModal(); addBubble("advisor", decisionText(d.kind, body.decision));
    stream(`/agent/sessions/${S.session.id}/resume`, { ...body, interrupt_id: d.interrupt_id });
  };
  $("#modalCard").replaceChildren(
    el("h3", {}, t("Auswahl bestätigen"), el("span", { class: "badge-hitl" }, "Human-in-the-Loop")),
    el("div", { class: "why" }, t("Nach der Bestätigung prüft F02 jede Position erneut mit dem konkreten Betrag und zusätzlich das Portfolio (R-03P).")),
    el("table", { class: "changes" }, el("thead", {}, el("tr", {}, el("th", {}, t("Produkt")), el("th", {}, t("Betrag (€)")))),
      el("tbody", {}, rows.map((r) => el("tr", {}, el("td", {}, r.name), el("td", {}, r.input))))),
    budgetWarning,
    el("div", { class: "foot" },
      el("div", { class: "muted" }, `${t("Summe")} `, sum, ` · ${t("Planbetrag {amount}", { amount: fmtEur(d.checks.planned_amount_eur) })}`),
      el("div", {}, el("button", { class: "btn", onclick: closeModal }, t("Später")), " ",
        el("button", { class: "btn danger", onclick: () => submit("REJECT") }, t("Verwerfen")), " ",
        el("button", { class: "btn primary", onclick: () => submit("APPROVE") }, t("Bestätigen")))));
  $("#modal").classList.remove("hidden");
}

// Eingabehilfe für „Ändern“: Der Core liest den Wert wie eine Notizangabe (deutsche Zahlen und Begriffe, Anlageziele nur
// aus dem Vokabular) – die englische Hilfe nennt deshalb Beträge ohne Tausendertrennzeichen und die deutschen Begriffe.
const EDIT_HINT = {
  horizon_years: "z. B. 8 Jahre", loss_capacity_eur: "z. B. 20.000 €", planned_amount_eur: "z. B. 50.000 €",
  objectives: "Vermögensaufbau, Altersvorsorge, Ertrag oder Kapitalerhalt", sustainability_min_share_pct: "z. B. 30 %",
  knowledge: "z. B. Fonds, ETF", risk_attitude: "z. B. aussitzen / verkaufen / nachkaufen",
};

function openProfileModal(d) {
  const pending = new Set(d.pending);
  const controls = {};
  const body = d.changes.map((c) => {
    let decisionCell;
    if (pending.has(c.change_id)) {
      const name = `dec-${c.change_id}`;
      const value = el("input", { type: "text", placeholder: t(EDIT_HINT[c.field] || "neuer Wert (bei Ändern)"), oninput: validate });
      const comment = el("input", { type: "text", placeholder: t("Begründung / Kundenaussage") });
      const radios = [["ACCEPT", "Übernehmen"], ["REJECT", "Ablehnen"], ["EDIT", "Ändern"]].map(([v, l]) =>
        el("label", {}, el("input", { type: "radio", name, value: v, onchange: validate }), ` ${t(l)}`));
      controls[c.change_id] = { name, value, comment };
      decisionCell = el("div", { class: "decision" }, el("div", { class: "opts" }, radios), value, comment);
    } else {
      decisionCell = el("span", { class: "muted" }, t(c.status === "CONFIRMS" ? "bestätigt – keine Entscheidung nötig" : "verworfen (nicht belegt/lesbar)"));
    }
    return el("tr", {},
      el("td", {}, el("b", {}, c.label)), el("td", {}, showField(c.field, c.current_value)), el("td", {}, showField(c.field, c.proposed_value)),
      el("td", {}, el("span", { class: "quote" }, c.evidence_quote), c.paragraph ? ` (¶${c.paragraph})` : "", el("div", { class: "muted" }, c.reason)),
      el("td", {}, el("span", { class: `status-badge ${c.status}` }, c.status)),
      el("td", {}, decisionCell));
  });
  const ok = el("button", { class: "btn primary", onclick: () => submit("APPROVE") }, t("Profil v{version} anlegen", { version: d.base_version + 1 }));
  // Jede offene Änderung braucht eine Entscheidung; „Ändern“ zusätzlich einen Wert – sonst lehnt der Core ab (422)
  // und die Bestätigung wäre verbraucht.
  function validate() {
    ok.disabled = Object.values(controls).some((c) => {
      const action = document.querySelector(`input[name="${c.name}"]:checked`)?.value;
      return !action || (action === "EDIT" && !c.value.value.trim());
    });
  }
  function submit(decision) {
    const decisions = Object.entries(controls).map(([id, c]) => ({
      change_id: id, action: document.querySelector(`input[name="${c.name}"]:checked`)?.value,
      value: c.value.value || null, comment: c.comment.value || null }));
    closeModal(); addBubble("advisor", decisionText(d.kind, decision));
    stream(`/agent/sessions/${S.session.id}/resume`, { decision, decisions, interrupt_id: d.interrupt_id });
  }
  $("#modalCard").replaceChildren(
    el("h3", {}, t("Profiländerungen bestätigen"), el("span", { class: "badge-hitl" }, "Human-in-the-Loop")),
    el("div", { class: "why" }, t("Das LLM hat nur Vorschläge mit Zitat geliefert; Abgleich und Status sind regelbasiert. Widersprüche (CONFLICT) müssen mit dem Kunden geklärt und entschieden werden.")),
    el("table", { class: "changes" }, el("thead", {}, el("tr", {}, ["Feld", "Profil", "Notiz", "Beleg", "Status", "Entscheidung"].map((h) => el("th", {}, t(h))))), el("tbody", {}, body)),
    el("div", { class: "foot" }, el("button", { class: "btn", onclick: closeModal }, t("Später")),
      el("button", { class: "btn danger", onclick: () => submit("CANCEL") }, t("Abbrechen")), ok));
  validate();
  $("#modal").classList.remove("hidden");
}

// ------------------------------------------------------------------ Graph / Trace

function updateProgress(step, state) {
  const phase = PROGRESS_PHASE[step.node];
  if (!phase) return;
  S.progressSteps.set(step.step_id, { phase, state });
  renderProgress();
}

function renderProgress() {
  const phases = new Map();
  for (const { phase, state } of S.progressSteps.values()) {
    if (!phases.has(phase) || PROGRESS_PRIORITY[state] > PROGRESS_PRIORITY[phases.get(phase)]) phases.set(phase, state);
  }
  $("#progressEmpty").hidden = phases.size > 0;
  $("#progressList").replaceChildren(...Array.from(phases, ([label, state]) =>
    el("li", { "data-state": state }, el("span", { class: "progress-dot", "aria-hidden": "true" }),
      el("span", {}, label), el("span", { class: "progress-status" }, PROGRESS_STATUS[state]))));
}

async function refreshAudit() {
  if (!S.session) return;
  const sessionId = S.session.id;
  const navigation = S.navigation;
  const res = await api(`/agent/audit?session_id=${encodeURIComponent(sessionId)}`);
  if (navigation !== S.navigation || sessionId !== S.session?.id) return;
  const v = res.verify, cs = $("#chainStatus");
  cs.className = v.valid ? "ok" : "bad";
  cs.textContent = v.valid ? t("✓ Hash-Kette gültig · {n} in dieser Sitzung", { n: res.events.length }) : t("✗ Kette gebrochen bei #{seq}", { seq: v.broken_at_seq });
  $("#auditList").replaceChildren(...res.events.slice().reverse().map((e) => el("li", {},
    el("div", { class: "row1" }, el("span", { class: "seq" }, `#${e.seq}`), el("span", { class: "type" }, e.body.event_type), el("span", { class: "actor" }, `${e.body.actor} · ${new Date(e.body.occurred_at).toLocaleTimeString(LOCALE)}`)),
    el("div", { class: "hash" }, `${e.hash.slice(0, 16)}… ← ${e.prev_hash.slice(0, 12)}…`),
    el("details", {}, el("summary", {}, "Payload"), el("pre", {}, JSON.stringify(e.body.payload, null, 1))))));
}

// ------------------------------------------------------------------ Architektur (Folie 7) mit Live-Status

const SYSTEM_STATUS = { active: t("aktiv"), demo: t("Demo-Daten"), prepared: t("vorbereitet"), planned: t("geplant"), off: t("aus"), warn: t("prüfen") };

let systemRequest = 0;
async function renderSystem() {
  const box = $("#systemBox");
  const request = ++systemRequest;
  let sys;
  try {
    sys = await api("/agent/system");
  } catch (e) {
    if (request === systemRequest) box.replaceChildren(el("p", { class: "warnbox" }, t("Architekturansicht nicht verfügbar: {error}", { error: e.message })));
    return;
  }
  if (request !== systemRequest) return;
  const pill = (status) => el("span", { class: `sys-pill s-${status}` }, SYSTEM_STATUS[status] || status);
  box.replaceChildren(
    el("div", { class: "sys-legend" }, Object.keys(SYSTEM_STATUS).map(pill)),
    ...sys.layers.map((layer) => el("section", { class: `sys-layer l-${layer.id}` },
      el("header", {}, el("b", {}, layer.title), el("span", {}, layer.subtitle)),
      el("ul", {}, layer.items.map((item) => el("li", { class: `s-${item.status}` },
        pill(item.status), el("div", {}, el("b", {}, item.name), el("span", { class: "sys-detail" }, item.detail))))))),
    el("section", { class: "sys-block" }, el("h4", {}, t("Externe Daten: so laufen sie ein")),
      el("ol", {}, sys.data_flow.map((line) => el("li", {}, line)))),
    el("section", { class: "sys-block" }, el("h4", {}, t("MCP-Server advisory-core: Lese-Tools (tools/list)")),
      el("p", { class: "hint" }, t(sys.tools.length
        ? "Der Q&A-Agent lädt sie live vom Server. Die Sitzung setzt der Agent bei jedem Aufruf, nicht das Modell; schreibende Schritte laufen über die Core-API."
        : "MCP-Server nicht erreichbar: Der Q&A-Agent antwortet mit Fundstellen aus der Vorlage.")),
      el("ul", { class: "sys-tools" }, sys.tools.map((tool) => el("li", {}, el("details", {},
        el("summary", {}, el("code", {}, tool.name), ` · ${tool.source}`),
        el("p", {}, tool.description),
        el("pre", {}, JSON.stringify({ name: tool.name, inputSchema: tool.inputSchema, annotations: tool.annotations }, null, 1))))))),
    el("section", { class: "sys-block" }, el("h4", {}, t("KI-Aufgaben mit versioniertem Prompt (Skills)")),
      el("p", { class: "hint" }, t("Prompt, Modell, Ausgabeformat und Absicherung sind ein Paket. Später lassen sie sich als Agent Skills bündeln.")),
      el("ul", { class: "sys-skills" }, sys.skills.map((skill) => el("li", {},
        el("div", {}, el("b", {}, skill.purpose), el("code", {}, skill.prompt), el("span", { class: "muted" }, `${skill.model} · ${skill.effort}`)),
        el("div", { class: "sys-detail" }, `${skill.output} · ${skill.guard}`))))));
}

function showBanner(text) {
  const banner = $("#appBanner");
  banner.textContent = text;
  banner.hidden = false;
}

function renderState(s) {
  S.session = s.session;
  S.values = s.values;
  S.recoverable = s.recoverable;
  setPending(s.interrupts[0] || null);
  if (S.profile?.version !== s.profile.version || S.validation?.status !== s.validation.status) {
    renderProfile(s.client, s.profile, s.validation, true);
  }
  renderChecklist();
  renderRecover(s);
  $("#stateBox").textContent = JSON.stringify({ next: s.next, interrupts: s.interrupts, values: s.values }, null, 2);
}

let stateRequest = 0;
async function refreshState(recoverInterrupt = false) {
  const sessionId = S.session?.id;
  if (!sessionId) return;
  const request = ++stateRequest;
  const s = await api(`/agent/sessions/${sessionId}`);
  if (request !== stateRequest || sessionId !== S.session?.id) return;
  renderState(s);
  if (recoverInterrupt && s.interrupts.length) {
    $("#runState").textContent = t("wartet auf Bestätigung");
    showInterrupt(s.interrupts[0]);
  }
}

// ------------------------------------------------------------------ Aktionen

function setRunning(on) {
  S.running = on;
  updateControls();
  renderRecover(S);
  if (!on && $("#runState").textContent === t("läuft …")) $("#runState").textContent = "";
}

function updateControls() {
  const blocked = !canSend();
  document.querySelectorAll("#sendBtn, #quick button, .clarify button, .profile-action").forEach((b) => { b.disabled = blocked; });
  $("#plusBtn").disabled = S.creating || !S.session;  // Erweiterungen sind auch während eines Laufs einsehbar
  const noteItem = $("#plusNote");
  if (noteItem) noteItem.disabled = blocked;
  // Tippen bleibt während eines Laufs möglich; ohne Sitzung nicht – ein Entwurf ginge beim Laden verloren.
  $("#chatInput").disabled = S.creating || !S.session;
  $("#clientSelect").disabled = S.creating;
  $("#newSessionBtn").disabled = S.creating;
  if ($(".assessment-review-button")) $(".assessment-review-button").disabled = S.running || S.pending?.kind !== "confirm_assessment";
  if ($("#editProfileBtn")) $("#editProfileBtn").disabled = blocked;
  $("#pendingBtn").disabled = S.running;
  // Beratungsdokumentation: Download aus dem Documentation Service des Core (über den Agenten)
  const docExport = $("#docExport");
  docExport.hidden = !S.session;
  if (S.session) docExport.href = API_BASE + documentationPath(S.session.id);
}

const documentationPath = (sessionId) => `/agent/sessions/${encodeURIComponent(sessionId)}/documentation`;

// Über fetch statt direkt über den Link: so gehen Zugangscode und eine andere Herkunft (GitHub Pages) mit. Den
// Dateinamen setzt der Core (Content-Disposition, vom Agenten per CORS freigegeben).
async function downloadDocumentation() {
  const r = await apiFetch(documentationPath(S.session.id), { headers: { "accept-language": LANG } });
  if (!r.ok) throw new Error(problemText(r.status, await r.text()));
  const name = /filename="([^"]+)"/.exec(r.headers.get("content-disposition") || "")?.[1] || "Beratungsdokumentation.html";
  const url = URL.createObjectURL(await r.blob());
  const link = el("a", { href: url, download: name, hidden: true });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

const sessionKey = (clientId) => `advisory.session.${clientId}`;
const GREETING = t("Wie kann ich bei dieser Beratung helfen?");

function clearSession() {
  stateRequest++;
  S.streamController?.abort();
  S.streamController = null;
  S.streamDone = null;  // neue Sitzung wartet nicht auf den abgebrochenen Stream der alten
  closeModal();
  S.session = null;
  S.client = null;
  S.profile = null;
  S.validation = null;
  S.run = null;
  S.followedRun = null;
  S.lastInterrupt = null;
  S.values = {};
  S.recoverable = false;
  S.activeSteps.clear();
  S.progressSteps.clear();
  setPending(null);
  setRunning(false);
  $("#sessionId").textContent = "";
  $("#runState").textContent = "";
  $("#feed").replaceChildren();
  $("#auditList").replaceChildren();
  $("#chainStatus").textContent = "";
  $("#stateBox").textContent = t("Noch kein Checkpoint.");
  $("#steps").replaceChildren();
  $("#technicalDetails").open = false;
  Flow.reset();
  $("#profileCard").replaceChildren(el("div", { class: "muted" }, t("Keine Sitzung")));
  $("#checklist").replaceChildren(el("li", { class: "muted" }, t("Keine Sitzung")));
  renderSuggestions();
  renderProgress();
}

function showSession(res) {
  clearSession();
  const { id, client_id } = res.session;
  S.session = res.session;
  $("#sessionId").textContent = id;
  renderProfile(res.client, res.profile, res.validation, true);
  localStorage.setItem(sessionKey(client_id), id);
  updateControls();
  refreshSessions().catch(console.warn);
}

// ------------------------------------------------------------------ Sitzungsverlauf je Kunde

const INTENT_SHORT = { RECOMMEND: t("Empfehlung"), SELECT: t("Auswahl"), ASSESS: t("Einzelprüfung"), QUESTION: t("Rückfrage"),
  EXTRACT_PROFILE: t("Notiz"), OUT_OF_SCOPE: t("Klärung") };

function fmtWhen(iso) {
  const d = new Date(iso);
  const time = d.toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" });
  return d.toDateString() === new Date().toDateString() ? t("Heute {time}", { time })
    : `${d.toLocaleDateString(LOCALE, { day: "2-digit", month: "2-digit" })} ${time}`;
}

let sessionsRequest = 0;
async function refreshSessions() {
  const clientId = S.session?.client_id;
  if (!clientId) return;
  const request = ++sessionsRequest;
  let list;
  try {
    list = await api(`/agent/clients/${encodeURIComponent(clientId)}/sessions`);
  } catch (e) {
    if (request === sessionsRequest) {
      $("#sessionList").replaceChildren(el("li", { class: "muted" }, t("Sitzungsliste nicht verfügbar ({error}).", { error: e.message })));
    }
    throw e;
  }
  if (request !== sessionsRequest || clientId !== S.session?.client_id) return;
  $("#sessionCount").textContent = String(list.length);
  $("#sessionList").replaceChildren(...list.map((s) => {
    const current = s.id === S.session?.id;
    const intents = (s.intents || []).map((i) => INTENT_SHORT[i] || i).filter((x, i, all) => x !== all[i - 1]);
    const open = s.last_status === "INTERRUPTED" ? t("Bestätigung offen") : s.last_status === "FAILED" ? t("unterbrochen") : null;
    return el("li", {}, el("button", { type: "button", class: `session-item${current ? " current" : ""}`,
      "aria-current": current ? "true" : null, title: s.id, onclick: () => switchSession(s.id) },
    el("span", { class: "s-row" }, el("span", {}, fmtWhen(s.started_at)),
      el("span", {}, s.planned_amount_eur == null ? t("ohne Betrag") : fmtEur(s.planned_amount_eur))),
    el("span", { class: "s-title" }, s.title === "Gesprächsnotiz (F01)" ? t(s.title) : s.title || t("Noch keine Anfrage")),
    el("span", { class: "s-meta" }, [t(s.turns === 1 ? "{n} Turn" : "{n} Turns", { n: s.turns }), intents.join(" → "), open].filter(Boolean).join(" · "))));
  }));
}

async function switchSession(id) {
  const clientId = S.session?.client_id;
  if (!clientId || S.creating || id === S.session?.id) return;
  await openSession(async () => {
    if (!await restoreSession(id, clientId)) throw new Error(t("Sitzung nicht gefunden"));
  });
}

async function openSession(load) {
  if (S.creating) return;
  S.creating = true;
  S.navigation++;
  clearSession();
  try {
    await load();
  } catch (e) {
    addBubble("error", t("Sitzung konnte nicht geöffnet werden: {error}", { error: e.message }));
  } finally {
    S.creating = false;
    updateControls();
  }
}

async function createSession(clientId, amount) {
  const res = await api("/agent/sessions", { method: "POST",
    body: JSON.stringify({ client_id: clientId, planned_amount_eur: amount }) });
  showSession(res);
  addBubble("agent", GREETING);
  refreshAudit().catch(console.warn);
}

// Das Erstgespräch aus dem Seed für 1024 hat einen eigenen Startbetrag; sonst ist der Betrag zunächst offen.
const startAmount = (clientId) => clientId === "1024" ? 50000 : null;

async function newSession() {
  const clientId = $("#clientSelect").value;
  if (!clientId) return;
  // Eine neue Sitzung desselben Kunden übernimmt den Anlagebetrag; ändern lässt er sich im Profilbereich.
  const amount = S.session?.client_id === clientId ? S.session.planned_amount_eur ?? null : startAmount(clientId);
  await openSession(() => createSession(clientId, amount));
  if (S.session) $("#chatInput").focus();
}

async function openCustomer() {
  const clientId = $("#clientSelect").value;
  if (!clientId || S.creating) return;
  localStorage.setItem("advisory.client", clientId);
  $("#chatInput").value = "";  // kein Entwurf zum nächsten Kunden mitnehmen
  $("#sessionList").replaceChildren();
  $("#sessionCount").textContent = "";
  await openSession(async () => {
    const id = localStorage.getItem(sessionKey(clientId));
    if (id && await restoreSession(id, clientId)) return;
    localStorage.removeItem(sessionKey(clientId));
    await createSession(clientId, startAmount(clientId));
  });
}

async function restoreSession(id, clientId) {
  const navigation = S.navigation;
  let runs, res;
  try {
    runs = await api(`/agent/sessions/${encodeURIComponent(id)}/transcript`);
    // Ergebniskarten aus dem Checkpoint braucht nur eine ältere Sitzung ohne gespeicherten Verlauf
    res = await api(`/agent/sessions/${encodeURIComponent(id)}${runs.length ? "" : "?include_results=true"}`);
  } catch (e) {
    if (e.status === 404) return false;
    throw e;
  }
  if (navigation !== S.navigation || res.session.client_id !== clientId || (S.session && S.session.id !== id)) return false;
  showSession(res);
  addBubble("agent", GREETING);
  const active = res.run?.active ? res.run.run_id : null;
  if (runs.length) replay(runs.filter((run) => run.run_id !== active));
  else await restoreLegacy(res, id);
  if (navigation !== S.navigation || S.session?.id !== id) return false;
  renderState(res);
  refreshAudit().catch(console.warn);
  $("#runState").textContent = res.interrupts.length ? t("wartet auf Bestätigung") : "";
  if (active) {
    followActiveRun(res.run);
  } else if (res.interrupts.length && res.interrupts[0].kind !== "confirm_assessment") {
    showInterrupt(res.interrupts[0]);
  }
  return true;
}

// Gespeicherter Verlauf (agent.transcript): dieselben Handler wie live, in Entstehungsreihenfolge – Chat, Karten,
// Schrittliste und LangGraph-Pfad je Turn. Ein Lauf ohne Abschluss (Prozess beendet) wird als abgebrochen markiert.
function replay(runs) {
  S.replaying = true;
  const ctx = { restore: true, echo: true };
  try {
    for (const run of runs) {
      for (const { event, data } of run.events) handle(event, data, ctx);
      if (!run.events.some((e) => e.event === "run_completed")) handle("run_completed", { run_id: run.run_id, status: "FAILED" }, ctx);
    }
  } finally {
    S.replaying = false;
    S.activeSteps.clear();
    renderChecklist();
  }
}

async function restoreLegacy(res, id) {
  // Sitzungen von vor dem Gesprächsverlauf: Nachrichten, dann Ergebnisse, Schritte aus der Audit-Kette
  for (const m of res.messages) addBubble(m.role, m.text);
  const cards = res.results || {};
  if (cards.extraction) addCard(extractionCard(cards.extraction));
  if (cards.assessment_set) addCard(matrixCard(cards.assessment_set));
  if (cards.recommendation) addCard(recommendationCard(cards.recommendation));
  if (cards.explanation) explanationCard(cards.explanation);
  if (cards.confirmation) addCard(confirmationCard(cards.confirmation));
  if (cards.standalone_assessment) renderAssessmentCard(cards.standalone_assessment);
  await restoreTrace(id).catch(() => {
    if (S.session?.id === id) $("#steps").append(el("li", {}, t("Prozessverlauf konnte nicht geladen werden.")));
  });
}

async function restoreTrace(id) {
  const navigation = S.navigation;
  const events = await api(`/agent/sessions/${encodeURIComponent(id)}/events`);
  if (navigation !== S.navigation || S.session?.id !== id) return;
  S.replaying = true;
  try {
    for (const { body, seq } of events) {
      if (!["AGENT_RUN_COMPLETED", "AGENT_RUN_FAILED"].includes(body.event_type)) continue;
      const run = body.payload;
      if (!Array.isArray(run.steps)) continue;
      handle("run_started", run, { restore: true });
      for (const entry of run.steps) handle(entry.event, entry.data, { restore: true });
      handle("run_completed", { ...run, audit_seq: seq }, { restore: true });
    }
  } finally {
    S.replaying = false;
    renderChecklist();
  }
}

const canSend = () => Boolean(S.session) && !S.creating && !S.running && !S.pending && !S.recoverable;

function send(text) {
  if (!canSend()) return false;
  addBubble("advisor", text);
  stream(`/agent/sessions/${S.session.id}/messages`, { text });
  return true;
}

// F01: Gesprächsnotiz als Anhang (PPT S. 6, Büroklammer im Eingabefeld) → Extraktion → Bestätigung je Änderung
const MAX_NOTE = 20000;
const SAMPLE_NOTES = { 1024: "static/demo/kunde-1024-2026-12-08.md" };  // statische Datei neben der Oberfläche

function sendNote(text) {
  if (!canSend()) return false;
  noteBubble({ chars: text.length, preview: text.slice(0, 280) });
  stream(`/agent/sessions/${S.session.id}/messages`, { text: "", attachment: { type: "note", text } });
  return true;
}

// ------------------------------------------------------------------ „+“-Menü: Notiz und Capability Interface

const CLIP_ICON = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M21 11.5l-8.6 8.6a5.5 5.5 0 0 1-7.8-7.8l8.6-8.6a3.7 3.7 0 0 1 5.2 5.2l-8.6 8.6a1.8 1.8 0 0 1-2.6-2.6l7.9-7.9" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';
let plusRequest = 0;

function closePlusMenu() {
  plusRequest++;
  $("#plusMenu").classList.add("hidden");
  $("#plusBtn").setAttribute("aria-expanded", "false");
}

async function togglePlusMenu() {
  const menu = $("#plusMenu");
  if (!menu.classList.contains("hidden")) return closePlusMenu();
  const request = ++plusRequest;
  $("#plusBtn").setAttribute("aria-expanded", "true");
  menu.classList.remove("hidden");
  const note = el("button", { type: "button", role: "menuitem", class: "plus-item", id: "plusNote", disabled: !canSend(),
    onclick: () => { closePlusMenu(); openNoteModal(); } },
    el("span", { class: "plus-ico", html: CLIP_ICON }),
    el("span", {}, el("b", {}, t("Gesprächsnotiz anhängen")), el("span", { class: "sub" }, t("F01 · Profilfelder mit wörtlichem Beleg"))));
  menu.replaceChildren(note, el("p", { class: "muted plus-wait" }, t("Capability Interface wird geladen …")));
  let ext;
  try {
    ext = await api("/agent/extensions");
  } catch (e) {
    if (request === plusRequest) menu.replaceChildren(note, el("p", { class: "warnbox" }, t("Erweiterungen nicht verfügbar: {error}", { error: e.message })));
    return;
  }
  if (request !== plusRequest) return;
  const pill = (status) => el("span", { class: `sys-pill s-${status}` }, SYSTEM_STATUS[status] || status);
  const entry = (name, sub, status, title) => el("li", { class: "plus-entry", title: title || "" },
    el("div", {}, el("b", {}, name), el("span", { class: "sub" }, sub)), pill(status));
  const reserved = (label) => el("li", { class: "plus-entry reserved" }, el("span", {}, `+ ${t(label)}`), el("span", { class: "sub" }, t("nach Freigabe")));
  const count = (list) => Object.entries(list.reduce((acc, x) => ({ ...acc, [x.status]: (acc[x.status] || 0) + 1 }), {}))
    .map(([status, n]) => `${n} ${SYSTEM_STATUS[status] || status}`).join(" · ");
  const accordion = (ev) => {  // immer nur eine Gruppe offen: das Menü bleibt über dem Eingabefeld überschaubar
    if (ev.target.open) menu.querySelectorAll(".plus-group[open]").forEach((d) => { if (d !== ev.target) d.open = false; });
  };
  const group = (title, list, items, addLabel) => el("details", { class: "plus-group", ontoggle: accordion },
    el("summary", { role: "menuitem" }, el("b", {}, title), el("span", { class: "sub" }, count(list))),
    el("ul", {}, items, reserved(addLabel)));
  menu.replaceChildren(note,
    el("div", { class: "plus-head" }, "Capability Interface"),
    group("MCP-Server", ext.mcp_servers, ext.mcp_servers.map((s) =>
      entry(s.name, s.tools?.length ? t("{n} Lese-Tools · nur lesend", { n: s.tools.length }) : s.description, s.status,
        s.tools?.length ? `${s.description}\n${s.tools.join(", ")}` : "")), "Server anbinden"),
    group("Skills", ext.skills, ext.skills.map((s) =>
      entry(s.name, s.model ? `${s.id} · ${s.model}` : `Agent Skill · ${s.source}${s.id}`, s.status, s.description)), "Skill hinzufügen"),
    group("Plugins", ext.plugins, ext.plugins.map((pl) =>
      entry(`${pl.name} ${pl.version}`, `MCP: ${pl.mcp_servers.join(", ")} · Skills: ${pl.skills.join(", ")}`, pl.status, pl.description)),
      "Plugin installieren"),
    el("p", { class: "plus-foot" }, ext.governance));
}

function openNoteModal() {
  if (!canSend()) return;
  const area = el("textarea", { rows: 12, maxlength: MAX_NOTE, "aria-label": t("Text der Notiz"), placeholder: t("Notiz aus dem Kundengespräch einfügen …") });
  const count = el("span", { class: "muted" });
  const ok = el("button", { type: "submit", class: "btn primary" }, t("Notiz auswerten"));
  const update = () => {
    count.textContent = t("{n} / {max} Zeichen", { n: area.value.length.toLocaleString(LOCALE), max: MAX_NOTE.toLocaleString(LOCALE) });
    ok.disabled = !area.value.trim();
  };
  area.addEventListener("input", update);
  const sampleUrl = SAMPLE_NOTES[S.session.client_id];
  const sample = sampleUrl ? el("button", { type: "button", class: "btn small", onclick: async () => {
    const r = await fetch(sampleUrl).catch(() => null);
    if (!r?.ok) return;
    area.value = await r.text();
    update();
    area.focus();
  } }, t("Beispielnotiz laden")) : null;
  const form = el("form", { class: "note-form" }, area,
    el("div", { class: "foot" }, el("div", { class: "note-tools" }, sample, count),
      el("div", {}, el("button", { type: "button", class: "btn", onclick: closeModal }, t("Abbrechen")), " ", ok)));
  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const text = area.value.trim();
    if (!text) return;
    closeModal();
    sendNote(text);
  });
  $("#modalCard").replaceChildren(
    el("h3", {}, t("Gesprächsnotiz auswerten (F01)"), el("span", { class: "badge-llm" }, "LLM · Structured Output")),
    el("div", { class: "why" }, t("Das LLM schlägt nur Profilwerte mit wörtlichem Beleg aus der Notiz vor. Abgleich mit dem Profil, "
      + "Status (bestätigt, Änderung, Widerspruch) und die neue Profilversion sind regelbasiert – jede Änderung entscheiden Sie.")),
    form);
  update();
  $("#modal").classList.remove("hidden");
  area.focus();
}

// Rückfrage-Buttons: {message} sendet (z. B. Einzelprüfung eines Produkts), {fill} kommt ins Eingabefeld
function clarify(option) {
  if (option.message) send(option.message);
  else if (option.fill) fillInput(option.fill);
  else if (option === "Empfehlung") send(RECOMMEND_PROMPT);
  else if (option === "Profil bearbeiten") openProfileEditor();
  else $("#chatInput").focus();
}

async function init() {
  const config = await api("/agent/config").catch(() => null);
  if (config?.access === "code" && !localStorage.getItem(ACCESS_KEY)) return askAccessCode(false);
  if (config && config.api !== API_VERSION) {
    showBanner(t("Der laufende Agent-Dienst ist älter als diese Oberfläche (API {api}, erwartet {expected}). "
      + "Bitte den Dienst neu starten (make dev) und die Seite neu laden.", { api: config.api ?? 1, expected: API_VERSION }));
  }
  const clients = await api("/agent/clients");
  const select = $("#clientSelect");
  select.replaceChildren(...clients.map((c) => el("option", { value: c.client_id }, clientLabel(c))));
  const knownClient = (id) => clients.some((client) => client.client_id === id);
  let selected = localStorage.getItem("advisory.client");
  const legacySession = localStorage.getItem("advisory.session");
  if (legacySession) {
    try {
      const { session } = await api(`/agent/sessions/${encodeURIComponent(legacySession)}`);
      if (knownClient(session.client_id)) {
        const key = sessionKey(session.client_id);
        if (!localStorage.getItem(key)) localStorage.setItem(key, session.id);
        if (!knownClient(selected)) selected = session.client_id;
      }
    } catch (e) {
      if (e.status !== 404) throw e;
    }
    localStorage.removeItem("advisory.session");
  }
  if (knownClient(selected)) select.value = selected;
  select.addEventListener("change", openCustomer);
  const showTab = (name) => {
    const tab = document.querySelector(`.tab[data-tab="${name}"]`);
    if (!tab) return;
    document.querySelectorAll(".tab, .tabpane").forEach((x) => x.classList.remove("active"));
    tab.classList.add("active"); $(`#tab-${name}`).classList.add("active");
    localStorage.setItem("advisory.tab", name);
    if (name === "audit") refreshAudit().catch(console.warn);
    if (name === "system") renderSystem();
  };
  document.querySelectorAll(".tab").forEach((tab) => tab.addEventListener("click", () => showTab(tab.dataset.tab)));
  showTab(localStorage.getItem("advisory.tab") || "graph");
  Flow.load().catch((e) => $("#flowBox").replaceChildren(el("p", { class: "warnbox" },
    t("LangGraph-Ansicht nicht verfügbar: {error}. Bitte den Agent-Dienst neu starten (make dev) und die Seite neu laden.", { error: e.message }))));
  $("#flowZoom").addEventListener("click", () => Flow.toggleBig());
  $("#flowFollow").addEventListener("click", () => Flow.follow());
  $("#plusBtn").addEventListener("click", togglePlusMenu);
  document.addEventListener("click", (e) => { if (!e.target.closest(".plus")) closePlusMenu(); });
  $("#chatForm").addEventListener("submit", (e) => { e.preventDefault(); const text = $("#chatInput").value.trim(); if (text && send(text)) $("#chatInput").value = ""; });
  $("#pendingBtn").addEventListener("click", () => { if (S.pending) showInterrupt(S.pending); });
  $("#newSessionBtn").addEventListener("click", newSession);
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!$("#plusMenu").classList.contains("hidden")) { closePlusMenu(); $("#plusBtn").focus(); }
    else if (!$("#modal").classList.contains("hidden")) closeModal();
    else Flow.toggleBig(false);
  });
  $("#auditRefresh").addEventListener("click", () => refreshAudit().catch(console.warn));
  $("#systemRefresh").addEventListener("click", renderSystem);
  $("#docExport").addEventListener("click", (e) => {
    e.preventDefault();
    downloadDocumentation().catch((error) => addBubble("error", t("Dokumentation nicht verfügbar: {error}", { error: error.message })));
  });
  await openCustomer();
}

// 401: Der Zugangsdialog ist schon offen (apiFetch) – keine zusätzliche Fehlermeldung
init().catch((e) => { if (e.status !== 401) addBubble("error", t("Start fehlgeschlagen: {error}", { error: e.message })); });
