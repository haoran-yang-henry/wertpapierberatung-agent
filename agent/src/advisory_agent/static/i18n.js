/* Sprache der Oberfläche: Deutsch (Quelle im Code) oder Englisch (Wörterbuch EN). Umschalten lädt die Seite neu.
 *
 * t("Deutscher Text mit {wert}", { wert }) liefert den Text in der gewählten Sprache; fehlt eine Übersetzung, bleibt er
 * deutsch. Der Agent antwortet über Accept-Language in derselben Sprache. Fachdokumente und Daten aus dem Core
 * (Begründung, Regeltexte, Validierungsbefunde, Vokabular) bleiben deutsch; die englische Oberfläche kennzeichnet die
 * Dokumente mit „Document in German“.
 */
"use strict";

const LANG = localStorage.getItem("advisory.lang") === "en" ? "en" : "de";
const LOCALE = LANG === "en" ? "en-GB" : "de-DE";

const EN = {
  // Kopf, Rahmen und statische Texte (index.html)
  "KI-Wertpapierberatung · Prototyp": "AI Investment Advice · Prototype",
  "KI-Wertpapierberatung": "AI Investment Advice",
  "Kunde": "Client",
  "Sprache": "Language",
  "Kundenkontext": "Client context",
  "Keine Sitzung": "No session",
  "Beratungsstatus": "Consultation status",
  "Sitzungen": "Sessions",
  "Dokumentation": "Documentation",
  "Beratungsdokumentation dieser Sitzung herunterladen (HTML, deutsch, druckfertig)":
    "Download the advisory documentation of this session (HTML, in German, print-ready)",
  "Dokumentation nicht verfügbar: {error}": "Documentation not available: {error}",
  // Zugangscode im öffentlichen Deployment
  "Zugangscode": "Access code",
  "Dieser Prototyp ist geschützt. Bitte den Zugangscode eingeben.": "This prototype is protected. Please enter the access code.",
  "Der Zugangscode ist nicht mehr gültig.": "The access code is no longer valid.",
  "Der Zugangscode ist falsch.": "The access code is wrong.",
  "Agent-Dienst nicht erreichbar.": "Agent service not reachable.",
  "Weiter": "Continue",
  "Beratung": "Consultation",
  "Bestätigung öffnen": "Open confirmation",
  "Neue Sitzung": "New session",
  "Notiz anhängen · MCP-Server · Skills · Plugins": "Attach note · MCP servers · skills · plugins",
  "Hinzufügen": "Add",
  "Frage oder Auftrag an den Assistenten …": "Question or task for the assistant …",
  "Senden": "Send",
  "Ablauf": "Progress",
  "Architektur": "Architecture",
  "Der Ablauf erscheint mit der ersten Nachricht.": "The progress appears with the first message.",
  "Technische Details": "Technical details",
  "Checkpoint-Zustand": "Checkpoint state",
  "Turns dieser Sitzung": "Turns of this session",
  "{n} Turn": "{n} turn",
  "{n} Turns": "{n} turns",
  "Aktueller Turn": "Current turn",
  "Vergrößern": "Enlarge",
  "Verkleinern": "Shrink",
  "LangGraph wird geladen …": "Loading LangGraph …",
  "Schichten wie auf Folie 7, Status aus dem laufenden System": "Layers as on slide 7, status from the running system",
  "Aktualisieren": "Refresh",
  "Wird geladen …": "Loading …",

  // Formate und Status
  "{amount} €": "€{amount}",
  "{amount} € in {product}": "€{amount} in {product}",
  "{n} Jahre": "{n} years",
  "{n} J.": "{n} yrs",
  "{n} Zeichen": "{n} characters",
  "{n} / {max} Zeichen": "{n} / {max} characters",
  "Heute {time}": "Today {time}",
  "ja": "yes",
  "nein": "no",
  "offen": "open",
  "geeignet": "suitable",
  "nicht geeignet": "not suitable",
  "Prüfung erforderlich": "review required",
  "Erfüllt": "Met",
  "Nicht erfüllt": "Not met",
  "Offen": "Open",
  "Erledigt": "Done",
  "Läuft": "Running",
  "Unterbrochen": "Interrupted",

  // Vorschläge und Rückfrage-Buttons (der Agent erkennt die englischen Formulierungen ebenfalls)
  "Welche Produkte passen?": "Which products fit?",
  "Welche Regeln gelten für diese Beratung?": "Which rules apply to this consultation?",
  "Prüfe die Geeignetheit von ": "Check the suitability of ",
  "Was bedeutet Risikoklasse {rc}?": "What does risk class {rc} mean?",
  "Vergleiche {a} und {b}.": "Compare {a} and {b}.",
  "Warum ist {product} geeignet?": "Why is {product} suitable?",
  "Warum ist {product} nicht geeignet?": "Why is {product} not suitable?",
  "Warum muss {product} manuell geprüft werden?": "Why does {product} need a manual review?",
  "Kundenprofil prüfen …": "Review client profile …",
  "Auswahl erfassen …": "Record selection …",
  "Text ins Eingabefeld übernehmen und Produktnamen ergänzen": "Puts the text in the input field; add the product name",
  "Text ins Eingabefeld übernehmen und Beträge anpassen": "Puts the text in the input field; adjust the amounts",
  "Empfehlung": "Recommendation",
  "Frage": "Question",
  "Profil bearbeiten": "Edit profile",

  // Regeln und Fortschritt
  "Kenntnisse und Erfahrungen des Kunden zur Produktkategorie (Kundenprofil)":
    "Client's knowledge and experience of the product category (client profile)",
  "Zielmarkt des Emittenten (EMT), abgeglichen mit Kundengattung, Kenntnisstufe und Anlagezielen aus dem Kundenprofil":
    "Issuer's target market (EMT), matched against client category, knowledge level and investment objectives from the client profile",
  "Kundenprofil prüfen": "Check client profile",
  "Quellen recherchieren": "Research sources",
  "Geeignetheit prüfen": "Check suitability",
  "Empfehlung erstellen": "Create recommendation",
  "Ergebnis erklären": "Explain result",
  "Beraterbestätigung": "Advisor confirmation",
  "Rückfrage beantworten": "Answer question",
  "Anfrage klären": "Clarify request",

  // Läufe und Verbindung
  "Verbindung unterbrochen – hänge mich wieder an ({n}/5) …": "Connection lost – reattaching ({n}/5) …",
  "Der Lauf wurde unterbrochen. Der Sitzungsstand wird neu geladen.": "The run was interrupted. Reloading the session state.",
  "Verbindung fehlgeschlagen: {error}": "Connection failed: {error}",
  "Beratungsstatus nicht verfügbar: {error}": "Consultation status unavailable: {error}",
  "Der letzte Lauf wurde unterbrochen": "The last run was interrupted",
  " (z. B. Neustart oder Core nicht erreichbar). ": " (e.g. restart or Core unreachable). ",
  "Er wird ab dem letzten Checkpoint fortgesetzt; bereits ausgeführte Core-Schritte werden dank Idempotency-Key nicht doppelt geschrieben.":
    "It resumes from the last checkpoint; Core steps that already ran are not written twice thanks to the idempotency key.",
  "Lauf fortsetzen": "Resume run",
  "Lauf (wieder angehängt)": "Run (reattached)",
  "Fortsetzung nach Abbruch": "Recovery after interruption",
  "Fortsetzung": "Continuation",
  "Lauf": "Run",
  "Lauf läuft weiter …": "Run continues …",
  "Fortsetzung ab letztem Checkpoint …": "Resuming from the last checkpoint …",
  "Fortsetzung nach Bestätigung …": "Continuing after confirmation …",
  "läuft …": "running …",
  "wartet auf Bestätigung": "awaiting confirmation",
  "KI-Entwurf · wird geprüft": "AI draft · being checked",
  "neuer Versuch mit Feedback": "retry with feedback",
  "Vorlage wird verwendet": "template is used",
  "Ausgabe-Guard hat blockiert (Versuch {n})": "Output guard blocked (attempt {n})",

  // Human-in-the-Loop
  "Entscheidungen zur Notiz übernommen": "Decisions on the note applied",
  "Profilaktualisierung abgebrochen": "Profile update cancelled",
  "Auswahl bestätigt": "Selection confirmed",
  "Auswahl geändert und bestätigt": "Selection changed and confirmed",
  "Auswahl verworfen": "Selection discarded",
  "Prüfergebnis bestätigt": "Assessment confirmed",
  "Prüfung ohne Bestätigung beendet": "Assessment closed without confirmation",
  "Entscheidung übermittelt": "Decision submitted",
  "Profiländerungen aus der Notiz warten auf Ihre Entscheidung": "Profile changes from the note await your decision",
  "Die Auswahl wartet auf Ihre Bestätigung": "The selection awaits your confirmation",
  "Das Prüfergebnis wartet auf Ihre Bestätigung": "The assessment result awaits your confirmation",
  "Bestätigung erforderlich": "Confirmation required",
  "Öffnen": "Open",
  "Prüfergebnis bestätigen": "Confirm assessment",
  "{product}: {status}. Die Bestätigung dokumentiert die Prüfung.": "{product}: {status}. Confirming documents the assessment.",
  "Später": "Later",
  "Ohne Bestätigung beenden": "Close without confirming",
  "Bestätigen": "Confirm",
  "Auswahl bestätigen": "Confirm selection",
  "Nach der Bestätigung prüft F02 jede Position erneut mit dem konkreten Betrag und zusätzlich das Portfolio (R-03P).":
    "After confirmation, F02 re-checks every position with its actual amount, plus the portfolio as a whole (R-03P).",
  "Die Auswahl übersteigt den Planbetrag um {amount}. Die Portfolioprüfung folgt nach der Bestätigung.":
    "The selection exceeds the planned amount by {amount}. The portfolio check follows after confirmation.",
  "Betrag (€)": "Amount (€)",
  "Summe": "Total",
  "Planbetrag {amount}": "planned amount {amount}",
  "Verwerfen": "Discard",
  "Profiländerungen bestätigen": "Confirm profile changes",
  "Das LLM hat nur Vorschläge mit Zitat geliefert; Abgleich und Status sind regelbasiert. Widersprüche (CONFLICT) müssen mit dem Kunden geklärt und entschieden werden.":
    "The LLM only supplied proposals with a quote; matching and status are rule-based. Conflicts (CONFLICT) must be clarified with the client and decided.",
  "Profil v{version} anlegen": "Create profile v{version}",
  "Abbrechen": "Cancel",
  "Übernehmen": "Accept",
  "Ablehnen": "Reject",
  "Ändern": "Change",
  "neuer Wert (bei Ändern)": "new value (for Change)",
  "Begründung / Kundenaussage": "Reason / client statement",
  "bestätigt – keine Entscheidung nötig": "confirmed – no decision needed",
  "verworfen (nicht belegt/lesbar)": "discarded (no evidence / unreadable)",
  // Werte für „Ändern“ liest der Core wie eine deutsche Notiz: Beträge ohne Tausenderpunkt, Begriffe auf Deutsch
  "z. B. 8 Jahre": "e.g. 8 years",
  "z. B. 20.000 €": "e.g. 20000 €",
  "z. B. 50.000 €": "e.g. 50000 €",
  "Vermögensaufbau, Altersvorsorge, Ertrag oder Kapitalerhalt": "Vermögensaufbau, Altersvorsorge, Ertrag or Kapitalerhalt",
  "z. B. 30 %": "e.g. 30 %",
  "z. B. Fonds, ETF": "e.g. Fonds, ETF",
  "z. B. aussitzen / verkaufen / nachkaufen": "e.g. aussitzen (hold) / verkaufen (sell) / nachkaufen (buy more)",

  // Ergebniskarten
  "Gesprächsnotiz": "Conversation note",
  "Eignungsmatrix (F02)": "Suitability matrix (F02)",
  "Profil v{version} · Betrag {amount} · regelbasiert, ohne LLM": "Profile v{version} · amount {amount} · rule-based, no LLM",
  "Kriterium": "Criterion",
  "Geeignetheitsprüfung": "Suitability check",
  "Anlagebetrag": "Investment amount",
  "Anlagehorizont": "Investment horizon",
  "Risikoprofil": "Risk profile",
  "Moderat (C)": "Moderate (C)",
  "Produkt": "Product",
  "Regeln prüfen": "Check rules",
  "Alle Regeln ansehen": "View all rules",
  "Prüfergebnis erklären": "Explain the result",
  "Regelbasierte Vorlage": "Rule-based template",
  "Erläuterung mit {model} priorisiert": "Explanation ordered by {model}",
  "Prüfung bestätigt · {advisor}": "Assessment confirmed · {advisor}",
  "Prüfergebnis prüfen": "Review assessment",
  "Empfehlung (F03)": "Recommendation (F03)",
  "nur SUITABLE · Fit-Score ohne Provisionen · {id}": "SUITABLE only · fit score without commissions · {id}",
  "Kein Produkt geeignet – keine Empfehlung (DelVO 2017/565 Art. 54 Abs. 10).":
    "No product is suitable – no recommendation (Delegated Regulation 2017/565, Art. 54(10)).",
  "ESG {esg} · Risiko {risk} · Kosten {cost} · Themen {themes}": "ESG {esg} · risk {risk} · cost {cost} · themes {themes}",
  "Begründung": "Rationale",
  "Entwurf · wird geprüft (G-01…G-05)": "Draft · being checked (G-01…G-05)",
  "Vorlage · {reason}": "Template · {reason}",
  "deterministisch": "deterministic",
  "LLM nicht verfügbar": "LLM unavailable",
  "keine geeigneten Produkte": "no suitable products",
  "Ausgabe-Guards nach 2 Versuchen nicht erfüllt": "output guards not met after 2 attempts",
  "KI-generierter Entwurf · vom Berater zu prüfen": "AI-generated draft · to be reviewed by the advisor",
  "Notizauswertung (F01)": "Note analysis (F01)",
  "{model} · Basis Profil v{version}": "{model} · based on profile v{version}",
  "Feld": "Field",
  "Profil": "Profile",
  "Notiz": "Note",
  "Beleg": "Evidence",
  "Status": "Status",
  "Entscheidung": "Decision",
  "Nicht erwähnt: {fields}": "Not mentioned: {fields}",
  "✓ {product}: {amount} – Nachprüfung {id}": "✓ {product}: {amount} – re-check {id}",
  "R-03P Portfolio: ": "R-03P portfolio: ",
  "Berater {advisor} · {when}": "Advisor {advisor} · {when}",

  // Kundenprofil und Bearbeitung
  "Kunde {id}": "Client {id}",
  "Bearbeiten": "Edit",
  "Risikoklasse": "Risk class",
  "Verlusttragfähigkeit": "Loss capacity",
  "Nachhaltigkeit": "Sustainability",
  "mind. {pct} % nachhaltig": "at least {pct} % sustainable",
  "keine Präferenz": "no preference",
  "Gilt für diese Beratung (R-03), ändern unter „Bearbeiten“": "Applies to this consultation (R-03); change it under “Edit”",
  "R-03 braucht den Betrag: unter „Bearbeiten“ erfassen": "R-03 needs the amount: enter it under “Edit”",
  "Abgleich mit dem Zielmarkt (R-04, R-05)": "Target market match (R-04, R-05)",
  "Kundengattung": "Client category",
  "Kenntnisstufe": "Knowledge level",
  "Anlageziele": "Investment objectives",
  "Kenntnisse": "Knowledge",
  "Profil v{version} · bestätigt am {date} · {source}": "Profile v{version} · confirmed on {date} · {source}",
  "aus dem CRM": "from the CRM",
  "vom Berater": "by the advisor",
  "Vor Prüfung und Empfehlung klären": "Resolve before assessment and recommendation",
  "Hinweis zum Profil": "Profile notice",
  "Mit Kunde prüfen …": "Review with client …",
  "Profilprüfung": "Profile check",
  "Profiländerungen offen": "Profile changes pending",
  "Gültig": "Valid",
  "Klärung nötig": "Needs clarification",
  "Geeignetheit": "Suitability",
  "{n} geprüft": "{n} checked",
  "Erstellt": "Created",
  "Keine passenden Produkte": "No suitable products",
  "Auswahl offen": "Selection pending",
  "Prüfung offen": "Assessment pending",
  "Prüfung bestätigt": "Assessment confirmed",
  "Schließen": "Close",
  "Kundenprofil bearbeiten": "Edit client profile",
  "Profil speichern": "Save profile",
  "Anlagebetrag übernehmen": "Apply investment amount",
  "bisher nicht erfasst": "not recorded yet",
  "Speichern legt eine neue Profilversion an und bestätigt die Angaben mit heutigem Datum (V-02). Die Angaben geben die Situation des Kunden wieder. Sie werden nicht an ein Produkt angepasst.":
    "Saving creates a new profile version and confirms the details with today's date (V-02). The details describe the client's situation. They are not adjusted to fit a product.",
  "Anlagehorizont (Jahre)": "Investment horizon (years)",
  "Verlusttragfähigkeit (€)": "Loss capacity (€)",
  "Nachhaltigkeit (%)": "Sustainability (%)",
  "Den Zielmarkt legt der Emittent je Produkt fest (EMT). Abgeglichen werden diese Angaben des Kunden.":
    "The issuer sets the target market per product (EMT). These client details are matched against it.",
  "Nicht im Zielmarkt-Vokabular, wird beim Speichern entfernt: {items}": "Not in the target-market vocabulary, removed on saving: {items}",
  "Kenntnisse und Erfahrungen": "Knowledge and experience",
  "Offene Angaben klären": "Resolve open details",
  "Mit dem Kunden geklärt. Die gespeicherten Angaben gelten für diese Notiz.": "Clarified with the client. The saved details apply to this note.",
  "Diese Beratung": "This consultation",
  "Anlagebetrag (€)": "Investment amount (€)",
  "Grundlage für R-03 (Verlusttragfähigkeit). Gilt nur für diese Sitzung und legt keine neue Profilversion an.":
    "Basis for R-03 (loss capacity). Applies to this session only and creates no new profile version.",
  "Das Kundenprofil wurde aktualisiert (v{version}). Bisherige Prüfungen gelten nicht mehr. Starten Sie bei Bedarf eine neue Eignungsprüfung.":
    "The client profile was updated (v{version}). Previous assessments no longer apply. Start a new suitability check if needed.",
  "Der Anlagebetrag dieser Beratung ist jetzt {after} (vorher {before}). Prüfungen und Empfehlungen zum alten Betrag gelten nicht mehr; sie werden mit der nächsten Anfrage neu erstellt.":
    "The investment amount for this consultation is now {after} (previously {before}). Assessments and recommendations for the old amount no longer apply; they are recreated with the next request.",

  // Audit, Architektur, Sitzungen
  "✓ Hash-Kette gültig · {n} in dieser Sitzung": "✓ Hash chain valid · {n} in this session",
  "✗ Kette gebrochen bei #{seq}": "✗ Chain broken at #{seq}",
  "aktiv": "active",
  "Demo-Daten": "demo data",
  "vorbereitet": "prepared",
  "geplant": "planned",
  "aus": "off",
  "prüfen": "check",
  "Architekturansicht nicht verfügbar: {error}": "Architecture view unavailable: {error}",
  "Externe Daten: so laufen sie ein": "External data: how it flows in",
  "MCP-Server advisory-core: Lese-Tools (tools/list)": "MCP server advisory-core: read tools (tools/list)",
  "Der Q&A-Agent lädt sie live vom Server. Die Sitzung setzt der Agent bei jedem Aufruf, nicht das Modell; schreibende Schritte laufen über die Core-API.":
    "The Q&A agent loads them live from the server. The agent sets the session on every call, not the model; write steps go through the Core API.",
  "MCP-Server nicht erreichbar: Der Q&A-Agent antwortet mit Fundstellen aus der Vorlage.":
    "MCP server unreachable: the Q&A agent answers with references from the template.",
  "KI-Aufgaben mit versioniertem Prompt (Skills)": "AI tasks with versioned prompts (skills)",
  "Prompt, Modell, Ausgabeformat und Absicherung sind ein Paket. Später lassen sie sich als Agent Skills bündeln.":
    "Prompt, model, output format and safeguard form one package. Later they can be bundled as Agent Skills.",
  "Wie kann ich bei dieser Beratung helfen?": "How can I help with this consultation?",
  "Noch kein Checkpoint.": "No checkpoint yet.",
  "Auswahl": "Selection",
  "Einzelprüfung": "Single check",
  "Rückfrage": "Question",
  "Klärung": "Clarification",
  "Sitzungsliste nicht verfügbar ({error}).": "Session list unavailable ({error}).",
  "Bestätigung offen": "Confirmation pending",
  "unterbrochen": "interrupted",
  "ohne Betrag": "no amount",
  "Noch keine Anfrage": "No request yet",
  "Gesprächsnotiz (F01)": "Conversation note (F01)",
  "Sitzung nicht gefunden": "Session not found",
  "Sitzung konnte nicht geöffnet werden: {error}": "Could not open the session: {error}",
  "Prozessverlauf konnte nicht geladen werden.": "Could not load the process history.",

  // „+“-Menü und Notiz
  "Gesprächsnotiz anhängen": "Attach conversation note",
  "F01 · Profilfelder mit wörtlichem Beleg": "F01 · profile fields with verbatim evidence",
  "Capability Interface wird geladen …": "Loading capability interface …",
  "Erweiterungen nicht verfügbar: {error}": "Extensions unavailable: {error}",
  "nach Freigabe": "after approval",
  "{n} Lese-Tools · nur lesend": "{n} read tools · read-only",
  "Server anbinden": "Connect server",
  "Skill hinzufügen": "Add skill",
  "Plugin installieren": "Install plugin",
  "Text der Notiz": "Note text",
  "Notiz aus dem Kundengespräch einfügen …": "Paste the note from the client meeting …",
  "Notiz auswerten": "Analyse note",
  "Beispielnotiz laden": "Load sample note",
  "Gesprächsnotiz auswerten (F01)": "Analyse conversation note (F01)",
  "Das LLM schlägt nur Profilwerte mit wörtlichem Beleg aus der Notiz vor. Abgleich mit dem Profil, Status (bestätigt, Änderung, Widerspruch) und die neue Profilversion sind regelbasiert – jede Änderung entscheiden Sie.":
    "The LLM only proposes profile values with verbatim evidence from the note. Matching against the profile, the status (confirmed, change, conflict) and the new profile version are rule-based – you decide every change.",

  // Start
  "Der laufende Agent-Dienst ist älter als diese Oberfläche (API {api}, erwartet {expected}). Bitte den Dienst neu starten (make dev) und die Seite neu laden.":
    "The running agent service is older than this UI (API {api}, expected {expected}). Please restart the service (make dev) and reload the page.",
  "LangGraph-Ansicht nicht verfügbar: {error}. Bitte den Agent-Dienst neu starten (make dev) und die Seite neu laden.":
    "LangGraph view unavailable: {error}. Please restart the agent service (make dev) and reload the page.",
  "Start fehlgeschlagen: {error}": "Start failed: {error}",

  // LangGraph-Ansicht (flow.js)
  "Notiz (F01)": "Note (F01)",
  "läuft": "running",
  "erledigt": "done",
  "wartet auf den Berater": "waiting for the advisor",
  "abgebrochen": "aborted",
  "abgeschlossen": "completed",
  "bedingt": "conditional",
  "LangGraph des Beratungsagenten mit dem Pfad des gewählten Turns": "LangGraph of the advisory agent with the path of the selected turn",
  "der Agent-Dienst liefert keine Topologie (ältere Version)": "the agent service returns no topology (older version)",
  "gestrichelt = bedingte Kante": "dashed = conditional edge",
  "Noch keine Turns in dieser Sitzung": "No turns in this session yet",
  "offline (Regeln und Vorlagen)": "offline (rules and templates)",
  "Der Pfad erscheint mit der ersten Nachricht. Knoten anklicken: Technik je Schritt.":
    "The path appears with the first message. Click a node to see the technology per step.",
  "Konfidenz {value}": "confidence {value}",
  "{n} Knoten durchlaufen": "{n} nodes traversed",
  "Langfuse-Trace dieses Turns ↗": "Langfuse trace of this turn ↗",
  "Knoten anklicken: Technik und Ergebnis des Schritts.": "Click a node to see the technology and result of the step.",
  "Knotendetails schließen": "Close node details",
  "{n}× ausgeführt": "{n}× executed",
  "In Turn {n} nicht durchlaufen.": "Not traversed in turn {n}.",
  "Noch kein Turn in dieser Sitzung.": "No turn in this session yet.",
  "Intent {intent} · Konfidenz {confidence} · {router}": "Intent {intent} · confidence {confidence} · {router}",
  "Versuch {n}: {guards} → {action}": "Attempt {n}: {guards} → {action}",
  "neuer Versuch": "retry",
  "Vorlage": "template",
};

function t(de, vars) {
  let text = LANG === "en" && typeof de === "string" ? EN[de] ?? de : de;
  if (vars && typeof text === "string") text = text.replace(/\{(\w+)\}/g, (match, key) => (key in vars ? String(vars[key]) : match));
  return text;
}

function setLang(lang) {
  if (lang === LANG) return;
  localStorage.setItem("advisory.lang", lang);
  location.reload();  // Texte, Agent-Sprache und Formate einheitlich neu aufbauen; die Sitzung lädt aus dem Checkpoint
}

// Statische Texte aus index.html: data-i18n (Textinhalt) und data-i18n-attr (Attribute, z. B. placeholder)
function applyI18n(root = document) {
  document.documentElement.lang = LANG;
  root.querySelectorAll(".lang-switch [data-lang]").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.lang === LANG));
    button.addEventListener("click", () => setLang(button.dataset.lang));
  });
  if (LANG === "de") return;
  document.title = t(document.title);
  root.querySelectorAll("[data-i18n]").forEach((node) => { node.textContent = t(node.textContent.replace(/\s+/g, " ").trim()); });
  root.querySelectorAll("[data-i18n-attr]").forEach((node) => {
    for (const name of node.dataset.i18nAttr.split(",")) {
      if (node.hasAttribute(name)) node.setAttribute(name, t(node.getAttribute(name)));
    }
  });
}

applyI18n();
