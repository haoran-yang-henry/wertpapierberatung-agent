/* LangGraph-Ansicht des Berater-Cockpits.
 *
 * Topologie: GET /agent/graph liefert Knoten und Kanten des kompilierten Graphen, dazu je Knoten die Art (KI, Fachlogik,
 * Recherche, Berater) und die eingesetzte Technik. Der Pfad entsteht aus denselben SSE-Ereignissen, die Chat und
 * Ergebniskarten aufbauen – live oder aus dem gespeicherten Gesprächsverlauf. Ein Turn ist eine Eingabe des Beraters
 * samt Fortsetzungen nach Bestätigungen. Nutzt $, el und openRecord aus app.js, Texte über t() aus i18n.js.
 */
"use strict";

const Flow = (() => {
  const tr = t;  // Übersetzung; „t“ steht in diesem Modul für den Turn
  const NS = "http://www.w3.org/2000/svg";
  const COL = 128, ROW = 38, NW = 108, NH = 28, PX = 10, PY = 12;
  const INTENT_TEXT = { RECOMMEND: tr("Empfehlung"), SELECT: tr("Auswahl"), ASSESS: tr("Einzelprüfung"), QUESTION: tr("Rückfrage"),
    EXTRACT_PROFILE: tr("Notiz (F01)"), OUT_OF_SCOPE: tr("Klärung") };
  const STATE_TEXT = { active: tr("läuft"), done: tr("erledigt"), wait: tr("wartet auf den Berater"), failed: tr("abgebrochen") };
  const TURN_TEXT = { RUNNING: tr("läuft"), COMPLETED: tr("abgeschlossen"), INTERRUPTED: tr("wartet auf Bestätigung"), FAILED: tr("abgebrochen") };
  const TURN_MARK = { RUNNING: "●", COMPLETED: "✓", INTERRUPTED: "‖", FAILED: "✗" };
  const F = { nodes: new Map(), edges: new Set(), els: new Map(), edgeEls: new Map(), kinds: {}, turns: [], cur: null,
    pinned: null, selected: null, frame: 0, svg: null, edgeGroup: null, config: null };

  const svg = (tag, attrs = {}, ...kids) => {
    const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) if (v !== undefined && v !== null) n.setAttribute(k, v);
    for (const kid of kids.flat()) if (kid != null) n.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    return n;
  };
  const terminal = (id) => id === "__start__" || id === "__end__";
  const size = (id) => terminal(id) ? [52, 20] : [NW, NH];
  const cx = (pos) => PX + pos[0] * COL + COL / 2;
  const cy = (pos) => PY + pos[1] * ROW + NH / 2;
  const fmtMs = (ms) => ms < 1000 ? `${ms} ms` : `${(ms / 1000).toLocaleString(LOCALE, { maximumFractionDigits: 1 })} s`;
  const shown = () => F.pinned || F.turns.at(-1) || null;

  // ---------------------------------------------------------------- Kantenführung

  function orth(points, r = 6) {
    // Polylinie mit abgerundeten Ecken
    let d = `M ${points[0][0]} ${points[0][1]}`;
    for (let i = 1; i < points.length - 1; i++) {
      const [px, py] = points[i - 1], [x, y] = points[i], [nx, ny] = points[i + 1];
      const d1 = Math.hypot(x - px, y - py), d2 = Math.hypot(nx - x, ny - y);
      if (!d1 || !d2) continue;
      const r1 = Math.min(r, d1 / 2), r2 = Math.min(r, d2 / 2);
      d += ` L ${x - (x - px) / d1 * r1} ${y - (y - py) / d1 * r1} Q ${x} ${y} ${x + (nx - x) / d2 * r2} ${y + (ny - y) / d2 * r2}`;
    }
    const [lx, ly] = points.at(-1);
    return `${d} L ${lx} ${ly}`;
  }

  // Liegt in Spalte col zwischen den Zeilen r1 und r2 ein anderer Knoten?
  const blocked = (col, r1, r2) => [...F.nodes.values()].some((n) => Math.abs(n.pos[0] - col) < 0.01 && n.pos[1] > r1 + 0.01 && n.pos[1] < r2 - 0.01);

  function route(e) {
    const a = F.nodes.get(e.source), b = F.nodes.get(e.target);
    const [ac, ar] = a.pos, [bc, br] = b.pos, [aw, ah] = size(a.id), [bw, bh] = size(b.id);
    const ax = cx(a.pos), ay = cy(a.pos), bx = cx(b.pos), by = cy(b.pos);
    const sameCol = Math.abs(ac - bc) < 0.01;
    if (Math.abs(ar - br) < 0.01) {  // gleiche Zeile
      const dir = bx > ax ? 1 : -1;
      return orth([[ax + dir * aw / 2, ay], [bx - dir * bw / 2, by]]);
    }
    if (b.id === "respond" && !(sameCol && !blocked(ac, ar, br))) {
      // Sammelschienen zur Antwort: linke Spalte außen links, sonst rechts der Knoten hinunter
      const side = ac < bc ? -1 : 1, rx = ax + side * (aw / 2 + (ac === bc ? 5 : 6)), yb = by - bh / 2 - 10;
      const tx = bx + (ac < bc ? -18 : ac > bc ? 18 : 6);
      return orth([[ax + side * aw / 2, ay], [rx, ay], [rx, yb], [tx, yb], [tx, by - bh / 2]]);
    }
    if (br < ar) {  // Schleife nach oben (Guard-Retry)
      const rx = Math.min(ax - aw / 2, bx - bw / 2) - 13;
      return orth([[ax - aw / 2, ay], [rx, ay], [rx, by], [bx - bw / 2, by]]);
    }
    if (sameCol) {
      if (!blocked(ac, ar, br)) return orth([[ax, ay + ah / 2], [bx, by - bh / 2]]);
      const rx = ax - aw / 2 - 7;  // überspringt Knoten: linke Schiene
      return orth([[ax - aw / 2, ay], [rx, ay], [rx, by], [bx - bw / 2, by]]);
    }
    if (br - ar > 2 || blocked(bc, ar, br)) {  // weiter Sprung in andere Spalte: Schiene zwischen den Spalten
      const dir = bc < ac ? -1 : 1, rx = ax + dir * (aw / 2 + 7);
      return orth([[ax + dir * aw / 2, ay], [rx, ay], [rx, by], [bx - dir * bw / 2, by]]);
    }
    const y1 = ay + ah / 2, y2 = by - bh / 2, m = (y2 - y1) / 2;
    return `M ${ax} ${y1} C ${ax} ${y1 + m} ${bx} ${y2 - m} ${bx} ${y2}`;
  }

  // ---------------------------------------------------------------- Aufbau (einmal je Seite)

  function nodeEl(n) {
    const [w, h] = size(n.id), end = terminal(n.id);
    const badge = svg("g", { class: "fbadge", transform: `translate(${w - 4} -2)` },
      svg("rect", { x: -11, y: -7, width: 22, height: 13, rx: 6.5 }), svg("text", { x: 0, y: 3, "text-anchor": "middle" }));
    const g = svg("g", { transform: `translate(${cx(n.pos) - w / 2} ${cy(n.pos) - h / 2})`, "data-node": n.id,
      tabindex: end ? null : 0, role: end ? null : "button", "aria-label": end ? null : `${n.label} · ${F.kinds[n.kind] || ""}` },
    svg("title", {}, [n.label, F.kinds[n.kind], n.tech].filter(Boolean).join("\n")),
    svg("rect", { class: "box", width: w, height: h, rx: end ? h / 2 : 7 }),
    svg("text", { class: "lbl", x: w / 2, y: h / 2 + 3.6, "text-anchor": "middle" }, n.short), badge);
    if (!end) {
      g.addEventListener("click", () => select(n.id));
      g.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); select(n.id); } });
    }
    F.els.set(n.id, { g, badge, badgeText: badge.querySelector("text") });
    return g;
  }

  function build(topo) {
    F.kinds = topo.kinds || {};
    F.nodes = new Map(topo.nodes.filter((n) => n.pos).map((n) => [n.id, n]));
    const edges = topo.edges.filter((e) => F.nodes.has(e.source) && F.nodes.has(e.target));
    F.edges = new Set(edges.map((e) => `${e.source}>${e.target}`));
    F.els.clear(); F.edgeEls.clear();
    const width = PX * 2 + COL * (Math.max(...[...F.nodes.values()].map((n) => n.pos[0])) + 1);
    const height = Math.max(...[...F.nodes.values()].map((n) => cy(n.pos) + size(n.id)[1] / 2)) + PY;
    const marker = (id) => svg("marker", { id, viewBox: "0 0 8 8", refX: 7, refY: 4, markerWidth: 6, markerHeight: 6, orient: "auto" },
      svg("path", { d: "M0 0 L8 4 L0 8 z" }));
    const lanes = (topo.lanes || []).map((l) => {
      const x = PX + l.col * COL + 3, y = PY + l.rows[0] * ROW;
      return svg("g", { class: "flane" }, svg("title", {}, `${l.title}: ${l.subtitle}`),
        svg("rect", { x, y, width: COL - 6, height: (l.rows[1] - l.rows[0]) * ROW, rx: 10 }),
        svg("text", { x: x + 8, y: y + 14 }, l.title));
    });
    F.edgeGroup = svg("g", { class: "fedges" }, edges.map((e) => {
      const key = `${e.source}>${e.target}`;
      const path = svg("path", { class: `fedge${e.conditional ? " cond" : ""}`, d: route(e), "marker-end": "url(#fa)" },
        svg("title", {}, `${e.source} → ${e.target}${e.conditional ? ` (${tr("bedingt")})` : ""}`));
      F.edgeEls.set(key, path);
      return path;
    }));
    F.svg = svg("svg", { viewBox: `0 0 ${width} ${height}`, class: "flow-svg", role: "group",
      "aria-label": tr("LangGraph des Beratungsagenten mit dem Pfad des gewählten Turns") },
    svg("defs", {}, marker("fa"), marker("fa-hot")), svg("g", { class: "flanes" }, lanes), F.edgeGroup,
    svg("g", { class: "fnodes" }, [...F.nodes.values()].map(nodeEl)));
    $("#flowBox").replaceChildren(F.svg);
  }

  async function load() {
    const [topo, config] = await Promise.all([api("/agent/graph"), api("/agent/config").catch(() => null)]);
    if (!Array.isArray(topo?.nodes)) throw new Error(tr("der Agent-Dienst liefert keine Topologie (ältere Version)"));
    F.config = config;
    build(topo);
    $("#flowLegend").replaceChildren(...Object.entries(F.kinds).map(([k, label]) => el("span", { class: `kind-chip k-${k}` }, label)),
      el("span", { class: "legend-edge" }, tr("gestrichelt = bedingte Kante")));
    paint();
  }

  // ---------------------------------------------------------------- Pfad je Turn aus dem Ereignisstrom

  function touch(t, id) {
    let e = t.nodes.get(id);
    if (!e) t.nodes.set(id, e = { state: null, counts: {}, ms: 0, items: [], active: new Set(), tools: [] });
    return e;
  }

  function enter(t, d) {
    const id = d.node;
    if (!F.nodes.has(id)) return;
    if (!t.seq.length && id === "ingest_message") t.edges.add("__start__>ingest_message");
    for (let i = t.seq.length - 1; i >= 0; i--) {  // Kante vom letzten Vorgänger, zu dem es eine gibt (Fan-out, Fortsetzung)
      const key = `${t.seq[i]}>${id}`;
      if (t.seq[i] !== id && F.edges.has(key)) { t.edges.add(key); break; }
    }
    t.seq.push(id);
    const e = touch(t, id);
    e.counts[t.runId] = (e.counts[t.runId] || 0) + 1;
    e.active.add(d.step_id || id);
    e.state = "active";
  }

  function leave(t, d) {
    const e = t.nodes.get(d.node);
    if (!e) return;
    e.active.delete(d.step_id || d.node);
    e.ms += d.duration_ms || 0;
    e.items.push({ label: d.label, summary: d.summary, ref: d.data_ref, ms: d.duration_ms });
    if (!e.active.size) e.state = "done";
  }

  function finish(t, d) {
    t.status = d.status || "COMPLETED";
    if (d.trace_url) t.trace = d.trace_url;
    if (d.audit_seq) t.audit = d.audit_seq;
    for (const e of t.nodes.values()) {
      if (!e.active.size) continue;
      e.state = t.status === "FAILED" ? "failed" : "wait";
      e.active.clear();
    }
    if (t.status === "COMPLETED" && t.nodes.has("respond")) {
      t.edges.add("respond>__end__");
      touch(t, "__end__").state = "done";
    }
  }

  function event(name, d = {}) {
    if (name === "run_started") {
      const resumed = Boolean(d.resume || d.recover) && F.turns.length > 0;
      let t = F.turns.at(-1);
      if (!resumed) {
        const input = d.input || {};
        t = { n: F.turns.length + 1, title: input.attachment ? tr("Gesprächsnotiz (F01)") : input.message || null,
          started: d.started_at || null, intent: null, planned: [], nodes: new Map(), seq: [], edges: new Set(), guards: [] };
        F.turns.push(t);
        touch(t, "__start__").state = "done";
        F.pinned = null;  // neuer Turn: live folgen
      }
      Object.assign(t, { runId: d.run_id, status: "RUNNING" });
      F.cur = t;
    } else if (F.cur) {
      const t = F.cur;
      if (name === "plan") Object.assign(t, { intent: d.intent, confidence: d.confidence, reason: d.reason,
        router: d.router_model, planned: (d.steps || []).map((s) => s.id) });
      else if (name === "step_started") enter(t, d);
      else if (name === "step_completed") leave(t, d);
      else if (name === "tool") t.nodes.get("qa_agent")?.tools.push(d);
      else if (name === "guard") t.guards.push(d);
      else if (name === "interrupt") { t.interrupt = d.kind; for (const e of t.nodes.values()) if (e.active.size) e.state = "wait"; }
      else if (name === "run_completed") finish(t, d);
      else return;
    } else return;
    schedule();
  }

  // ---------------------------------------------------------------- Darstellung

  function schedule() { if (!F.frame) F.frame = requestAnimationFrame(paint); }

  function paint() {
    F.frame = 0;
    renderTurns();
    renderDetail();
    if (!F.svg) return;
    const t = shown(), planned = new Set(t?.planned || []);
    for (const [id, { g, badge, badgeText }] of F.els) {
      const e = t?.nodes.get(id);
      const state = e?.state || (planned.has(id) ? "planned" : t ? "idle" : "");
      g.setAttribute("class", ["fnode", `k-${F.nodes.get(id).kind}`, terminal(id) ? "terminal" : "", state && `s-${state}`,
        F.selected === id ? "sel" : ""].filter(Boolean).join(" "));
      const count = e ? Math.max(0, ...Object.values(e.counts)) : 0;
      const mark = e?.state === "wait" ? "‖" : count > 1 ? `×${count}` : "";
      badge.style.display = mark ? "" : "none";
      badgeText.textContent = mark;
    }
    for (const [key, path] of F.edgeEls) {
      const hot = Boolean(t?.edges.has(key));
      path.classList.toggle("hot", hot);
      path.classList.toggle("dim", Boolean(t) && !hot);
      path.setAttribute("marker-end", hot ? "url(#fa-hot)" : "url(#fa)");
      if (hot) F.edgeGroup.append(path);  // befahrene Kanten obenauf
    }
  }

  function renderTurns() {
    const box = $("#flowTurns");
    const current = shown();
    box.replaceChildren(...(F.turns.length ? F.turns.map((t) => el("button", {
      type: "button", class: `turn ${t.status}${t === current ? " on" : ""}`, "aria-pressed": String(t === current),
      title: [t.title, TURN_TEXT[t.status]].filter(Boolean).join(" · "), onclick: () => pin(t),
    }, el("span", { class: "tm", "aria-hidden": "true" }, TURN_MARK[t.status] || "●"), `${t.n} · ${INTENT_TEXT[t.intent] || "Turn"}`))
      : [el("span", { class: "muted" }, tr("Noch keine Turns in dieser Sitzung"))]));
    $("#flowFollow").hidden = !F.pinned;
  }

  function runtimeLine() {
    const c = F.config;
    if (!c) return null;
    return el("div", { class: "fd-runtime" }, `LLM ${c.llm_online ? "online" : tr("offline (Regeln und Vorlagen)")} · Checkpointer ${c.checkpointer}`
      + ` · Tracing ${c.langfuse_enabled ? "Langfuse" : tr("aus")}`);
  }

  function turnSummary(t) {
    if (!t) return [el("p", { class: "muted" }, tr("Der Pfad erscheint mit der ersten Nachricht. Knoten anklicken: Technik je Schritt.")), runtimeLine()];
    const steps = [...t.nodes.keys()].filter((id) => !terminal(id)).length;
    const confidence = t.confidence != null
      ? ` · ${tr("Konfidenz {value}", { value: Number(t.confidence).toLocaleString(LOCALE, { maximumFractionDigits: 2 }) })}` : "";
    const route = t.intent ? `Router: ${t.intent}${confidence}${t.router ? ` · ${t.router}` : ""}` : null;
    return [
      el("div", { class: "fd-head" }, el("b", {}, `Turn ${t.n} · ${INTENT_TEXT[t.intent] || "…"}`),
        el("span", { class: `turn-status ${t.status}` }, TURN_TEXT[t.status] || t.status)),
      t.title ? el("p", { class: "fd-quote" }, t.title) : null,
      el("div", { class: "fd-sum" }, [tr("{n} Knoten durchlaufen", { n: steps }), route, t.audit ? `Audit #${t.audit}` : null].filter(Boolean).join(" · ")),
      t.trace ? el("a", { href: t.trace, target: "_blank", rel: "noopener" }, tr("Langfuse-Trace dieses Turns ↗")) : null,
      el("p", { class: "muted" }, tr("Knoten anklicken: Technik und Ergebnis des Schritts.")), runtimeLine(),
    ];
  }

  function renderDetail() {
    const box = $("#flowDetail");
    const t = shown(), n = F.selected ? F.nodes.get(F.selected) : null;
    if (!n) { box.replaceChildren(...turnSummary(t).filter(Boolean)); return; }
    const e = t?.nodes.get(n.id);
    const count = e ? Math.max(0, ...Object.values(e.counts)) : 0;
    const item = (x) => el("li", {}, x.summary || x.label || "", x.ms != null ? el("span", { class: "muted" }, ` · ${fmtMs(x.ms)}`) : null,
      x.ref ? el("button", { class: "btn small record-ref", onclick: () => openRecord(x.ref) }, x.ref.id) : null);
    box.replaceChildren(...[
      el("div", { class: "fd-head" }, el("span", { class: `kind-chip k-${n.kind}` }, F.kinds[n.kind] || n.kind),
        el("button", { class: "btn small", onclick: () => select(null), "aria-label": tr("Knotendetails schließen") }, "×")),
      el("div", { class: "fd-title" }, el("b", {}, n.label), el("code", {}, n.id)),
      n.tech ? el("p", { class: "fd-tech" }, n.tech) : null,
      e ? el("div", { class: "fd-run" }, el("b", {}, `Turn ${t.n}: ${STATE_TEXT[e.state] || "–"}`),
        e.ms ? ` · ${fmtMs(e.ms)}` : "", count > 1 ? ` · ${tr("{n}× ausgeführt", { n: count })}` : "")
        : el("p", { class: "muted" }, t ? tr("In Turn {n} nicht durchlaufen.", { n: t.n }) : tr("Noch kein Turn in dieser Sitzung.")),
      n.id === "route_intent" && t?.intent ? el("p", { class: "fd-sum" },
        tr("Intent {intent} · Konfidenz {confidence} · {router}", { intent: t.intent, confidence: t.confidence ?? "–", router: t.router || "" }),
        t.reason ? el("div", { class: "muted" }, t.reason) : null) : null,
      e?.items.length ? el("ul", { class: "fd-items" }, e.items.map(item)) : null,
      e?.tools.length ? el("ul", { class: "fd-items" }, e.tools.map((x) => el("li", {}, el("b", {}, x.tool), ` · ${x.preview || ""}`))) : null,
      n.id === "check_explanation" && t?.guards.length ? el("ul", { class: "fd-items" }, t.guards.map((g) => el("li", {},
        tr("Versuch {n}: {guards} → {action}", { n: g.attempt, guards: g.violations.map((v) => v.guard).join(", "),
          action: tr(g.action === "retry" ? "neuer Versuch" : "Vorlage") })))) : null,
    ].filter(Boolean));
  }

  function pin(t) { F.pinned = t === F.turns.at(-1) ? null : t; schedule(); }
  function select(id) { F.selected = id && F.selected !== id ? id : null; schedule(); }
  function reset() { Object.assign(F, { turns: [], cur: null, pinned: null, selected: null }); schedule(); }
  function toggleBig(on) {
    const stage = $("#flowStage");
    const big = stage.classList.toggle("big", on);
    $("#flowZoom").textContent = tr(big ? "Verkleinern" : "Vergrößern");
  }

  return { load, reset, event, select, toggleBig, follow: () => pin(F.turns.at(-1)) };
})();
