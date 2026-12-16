/* SCOPE-X Constraint Lab dashboard (vanilla JS SPA). The store backend stays; this UI only tests constraints. */
(function () {
  const $ = (sel, root = document) => root.querySelector(sel);
  const view = $("#view");
  const C = window.BZCharts;
  const state = { health: null, testbed: null, timers: [], lab: { test: null, poll: null, scale: null, shieldPoll: null, drop: null } };
  /** Interval that is cleared automatically when the user changes page. */
  const every = (fn, ms) => { const id = setInterval(fn, ms); state.timers.push(id); return id; };
  /** Where live results were measured (set by the server via SCOPEX_TESTBED_LABEL). */
  const LABEL = () => (state.health && state.health.testbed_label) || "validated on local testbed";
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const ago = (ts) => { if (!ts) return "–"; const s = Math.max(0, Date.now() / 1000 - ts); return s < 60 ? `${Math.round(s)}s ago` : s < 3600 ? `${Math.round(s / 60)}m ago` : new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }); };

  /** Read-only snapshot mode (static hosting, e.g. Vercel): GETs come from /snapshot/*.json, writes are refused. */
  const DEMO = window.SCOPEX_DEMO || null;
  const snapKey = (path) => path.replace(/^\/api\//, "").replace(/[/?=&]/g, "_") + ".json";
  async function demoApi(path, opts) {
    const method = (opts.method || "GET").toUpperCase();
    let file = snapKey(path);
    if (method !== "GET") { const e = new Error("Read-only snapshot: run the lab locally (python -m storefront) to change settings or start tests."); e.status = 405; throw e; }
    const res = await fetch("/snapshot/" + file);
    if (!res.ok) { const e = new Error("Not in this snapshot."); e.status = 404; throw e; }
    return res.json();
  }

  async function api(path, opts = {}) {
    if (DEMO) return demoApi(path, opts);
    let token = "";
    try { token = localStorage.getItem("scopex_lab_token") || ""; } catch { /* storage blocked */ }
    const res = await fetch(path, { headers: { "content-type": "application/json", ...(token ? { "x-lab-token": token } : {}) }, credentials: "same-origin", ...opts });
    if (res.status === 401 && !opts._retried) {
      const t = window.prompt("This lab is write-protected. Enter the lab token to run tests or change settings:");
      if (t) { try { localStorage.setItem("scopex_lab_token", t.trim()); } catch { /* storage blocked */ } return api(path, { ...opts, _retried: true }); }
    }
    const text = await res.text();
    let data;
    try { data = text ? JSON.parse(text) : {}; } catch { data = { detail: text }; }
    if (!res.ok) {
      const d = data.detail;
      const msg = typeof d === "string" ? d : d && d.message ? d.message : JSON.stringify(d);
      const err = new Error(msg || res.statusText);
      err.status = res.status; err.data = data;
      throw err;
    }
    return data;
  }

  // ------------------------------------------------------------------ shell
  const ICON = {
    overview: '<rect x="3" y="3" width="7" height="7" rx="2"/><rect x="14" y="3" width="7" height="7" rx="2"/><rect x="3" y="14" width="7" height="7" rx="2"/><rect x="14" y="14" width="7" height="7" rx="2"/>',
    live: '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
    model: '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>',
    shield: '<path d="M12 3 4 6v6c0 4.5 3.4 8.2 8 9 4.6-.8 8-4.5 8-9V6l-8-3Z"/>',
    repo: '<ellipse cx="12" cy="5.5" rx="8" ry="2.5"/><path d="M4 5.5v6c0 1.4 3.6 2.5 8 2.5s8-1.1 8-2.5v-6M4 11.5v6c0 1.4 3.6 2.5 8 2.5s8-1.1 8-2.5v-6"/>',
    server: '<rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/><path d="M7 7.5h.01M7 16.5h.01"/>',
    gauge: '<path d="M12 14 16 9"/><path d="M3.5 17a9 9 0 1 1 17 0"/>',
    alert: '<path d="M12 3 2 20h20L12 3Z"/><path d="M12 10v4M12 17h.01"/>',
    target: '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3.5"/>',
    list: '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
    sweep: '<path d="M3 20 9 13l4 4 8-11"/><path d="M15 6h6v6"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    inject: '<path d="m18 2 4 4M17 7l3-3M19 9 9 19l-4 1 1-4L16 6l3 3ZM14 8l2 2M11 11l2 2"/>',
    ai: '<path d="M12 3a4 4 0 0 1 4 4c1.7.4 3 1.9 3 3.7 0 1-.4 1.9-1 2.6M12 3a4 4 0 0 0-4 4c-1.7.4-3 1.9-3 3.7 0 2.1 1.7 3.8 3.8 3.8M12 3v18M8 21h8"/>',
    sites: '<rect x="2" y="4" width="20" height="7" rx="2"/><rect x="2" y="13" width="20" height="7" rx="2"/><path d="M6 7.5h.01M6 16.5h.01"/>',
    math: '<path d="M4 4h16M9 4l-3 16M15 4l3 16M4 11h16M3 18h7"/>',
    arch: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="8.5" y="14" width="7" height="7" rx="1"/><path d="M6.5 10v2a2 2 0 0 0 2 2h0M17.5 10v2a2 2 0 0 1-2 2h0"/>',
    results: '<path d="M3 3v18h18M7 14l3-3 3 3 5-6"/>',
    story: '<path d="M5 3h14a1 1 0 0 1 1 1v16l-4-3-4 3-4-3-4 3V4a1 1 0 0 1 1-1z"/>',
    thesis: '<path d="M3 3v18h18"/><path d="M7 15c3-1 4-9 7-9s3 5 6 4"/><circle cx="7" cy="15" r="1.3"/><circle cx="20" cy="10" r="1.3"/>',
    map: '<path d="M3 6l6-2 6 2 6-2v14l-6 2-6-2-6 2V6ZM9 4v14M15 6v14"/>',
    advisor: '<path d="M9 18h6M10 21h4M12 3a6 6 0 0 0-4 10.5c.7.7 1 1.5 1 2.5h6c0-1 .3-1.8 1-2.5A6 6 0 0 0 12 3Z"/>',
    predict: '<path d="M3 3v18h18"/><path d="M6 18 20 4"/><circle cx="10" cy="11" r="1.3"/><circle cx="16" cy="13" r="1.3"/>',
    transfer: '<path d="M4 8h14l-3-3M20 16H6l3 3"/>',
    formal: '<path d="M12 3 4 6v6c0 4.5 3.4 8.2 8 9 4.6-.8 8-4.5 8-9V6l-8-3Z"/><path d="m8.5 12 2.5 2.5 4.5-5"/>',
    logs: '<path d="M5 4h14v16H5zM8 8h8M8 12h8M8 16h5"/>',
    compare: '<path d="M12 3v18M5 21h14M5 7l-3 7a3 3 0 0 0 6 0L5 7Zm14 0-3 7a3 3 0 0 0 6 0l-3-7ZM5 7h14"/>',
    failures: '<path d="M12 3 2 20h20L12 3Z"/><path d="M12 10v4M12 17h.01"/>',
    experiments: '<path d="M9 3h6M10 3v6l-5 9a2 2 0 0 0 1.7 3h10.6a2 2 0 0 0 1.7-3l-5-9V3"/><path d="M7.5 14h9"/>',
    policy: '<path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6"/>',
  };
  const icon = (name, size = 18) => `<svg viewBox="0 0 24 24" width="${size}" height="${size}" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON[name]}</svg>`;
  const PAGES = [
    { id: "overview", hash: "#/", label: "Overview", title: "Overview", sub: "Live state of the testbed, its constraints and recent runs." },
    { id: "live", hash: "#/live", label: "Live tests", title: "Live tests", sub: "Run sweeps, spikes and steady load against the local testbed and watch the SLO bound." },
    { id: "model", hash: "#/model", label: "What-if (testbed)", title: "What-if on the real testbed", sub: "Change one infrastructure setting, re-run a real sweep at each value, and see how the measured SLO bound moves." },
    { id: "shield", hash: "#/shield", label: "Flash-sale shield", title: "Flash-sale shield", sub: "Waiting room, stock reservations and bot defence, plus the off-vs-on drop test." },
    { id: "repo", hash: "#/repo", label: "Repository", title: "Constraint repository", sub: "Constraints measured on the real testbed, how they move when a setting changes, and how the model-learned rules hold up on real data." },
    { id: "inject", hash: "#/inject", label: "Inject", title: "Inject: play with the Flutterzon website", sub: "Inject delays, errors, outages, slow databases, limits and load into the live Flutterzon website and watch it respond. Real requests, real measurements; every change is logged and faults switch themselves off." },
    { id: "ai", hash: "#/ai", label: "AI summary", title: "AI diagnosis", sub: "Ask an AI to read the live metrics and explain, in plain English, what is going wrong right now and what to change." },
    { id: "sites", hash: "#/sites", label: "Monitored sites", title: "Monitored websites", sub: "Server-side monitoring (from Prometheus via the monitor) for every website: the Amazon clone (Flutterzon) and the Myntra clone. Switch sites to compare." },
    { id: "math", hash: "#/math", label: "How it works", title: "The maths behind SCOPE-X", sub: "Z3 (SMT), the CEGIS verification loop, constraint learning, Bayesian search and boundary bisection — each explained, with this project's real learned constraints and verification run shown live." },
    { id: "formal", hash: "#/formal", label: "Verified checkout", title: "Verified checkout", sub: "A model-checked checkout: the flaws found in the original, the repair, and fault tests on the real code." },
    { id: "logs", hash: "#/logs", label: "Log intelligence", title: "Log intelligence", sub: "Spot problems in logs with regex rules, then BERT embeddings with DBSCAN clustering, then a few-shot LLM for what is left." },
    { id: "thesis", hash: "#/thesis", label: "Relearn after change", title: "Relearning after a change", sub: "The research question: after an infrastructure change, does reusing old knowledge need fewer experiments than starting again? Simulated, over many seeds, including where it fails." },
    { id: "map", hash: "#/map", label: "Boundary map", title: "Live boundary map", sub: "Change the system and watch the safe/violating boundary being found again, experiment by experiment." },
    { id: "advisor", hash: "#/advisor", label: "Capacity advisor", title: "Capacity advisor", sub: "From expected traffic to the cheapest measured configuration, checked in model and then on the testbed." },
    { id: "predict", hash: "#/predict", label: "Prediction vs reality", title: "Prediction vs reality", sub: "Forecast before testing, and an honest scorecard of past forecasts." },
    { id: "transfer", hash: "#/transfer", label: "Cross-app transfer", title: "Does a constraint transfer?", sub: "The same load probe on both websites, compared boundary to boundary." },
    { id: "story", hash: "#/story", label: "Guided demo", title: "One-click guided demo", sub: "Watch the whole pipeline end to end: a healthy site, an injected fault that breaks the SLO, the monitor naming the bottleneck, a sweep that learns the boundary, and recovery — hands-off." },
    { id: "compare", hash: "#/compare", label: "Before / after", title: "Before / after: baselines vs SCOPE-X", sub: "Fixed replicas, Kubernetes HPA and queue-backlog scaling against SCOPE-X on the same workload, with Welch's t-test. Simulated runs, read from results/." },
    { id: "failures", hash: "#/failures", label: "Failure visualisation", title: "Failure visualisation", sub: "SLO violations and error rates per strategy and workload, plus how long each strategy takes to recover. Simulated runs, read from results/." },
    { id: "experiments", hash: "#/experiments", label: "Experiment tracker", title: "Experiment tracker", sub: "Every recorded experiment (train and held-out) and how quickly Bayesian optimisation, random and grid search learn the SLO boundary." },
    { id: "policy", hash: "#/policy", label: "Policy engine", title: "Policy engine", sub: "Give the adaptive decision engine the cluster's current state and see the action it recommends, the candidates it rejected and why." },
    { id: "results", hash: "#/results", label: "Results & validity", title: "Results and validity", sub: "Every saved experiment run as a reproducible row: config, measured SLO boundary, p95, load-generator saturation and git commit. Export to CSV." },
    { id: "arch", hash: "#/arch", label: "Architecture", title: "Architecture & limitations", sub: "How the pieces fit together, and an honest list of what this testbed does and does not prove." },
  ];

  function initShell() {
    if (DEMO) {
      const d = $("#demo-note");
      d.hidden = false;
      d.innerHTML = `<b>Read-only snapshot.</b> Results below were measured on the local SCOPE-X testbed on ${esc(DEMO.captured)} and are shown as recorded. Controls are disabled here; run <code>python -m storefront</code> locally to run tests.`;
    }
    $("#nav").innerHTML = PAGES.map((p) => `<a href="${p.hash}" data-page="${p.id}">${icon(p.id)}<span>${p.label}</span></a>`).join("");
    pollHealth();
    setInterval(pollHealth, 3000);
  }

  async function pollHealth() {
    try {
      const h = await api("/api/health");
      state.health = h;
      const p95 = Math.max(h.store_p95_ms || 0, h.load_test_p95_ms || 0);
      $("#health-dot").className = "dot " + (h.testbed === "running" ? h.level : "off");
      $("#health-title").textContent = h.testbed === "running" ? `Testbed ${h.level}` : `Testbed ${h.testbed}`;
      $("#health-sub").textContent = `p95 ${p95 ? Math.round(p95) + " ms" : "–"} · SLO ${h.slo.p95_ms} ms`;
      const banner = $("#banner");
      if (h.testbed === "running" && h.level === "degraded") {
        banner.className = "banner show degraded";
        banner.innerHTML = `<b>SLO violated right now.</b> Live p95 ${Math.round(p95)} ms vs ${h.slo.p95_ms} ms${h.error_pct > h.slo.error_pct ? `, errors ${h.error_pct}% vs ${h.slo.error_pct}%` : ""}.`;
      } else if (h.testbed !== "running") {
        banner.className = "banner show busy";
        banner.textContent = h.testbed === "starting" ? "Starting the testbed services…" : `Testbed is ${h.testbed}. Apply a config on the Live tests page.`;
      } else banner.className = "banner";
      if (state.page === "overview") renderQuick();
    } catch { /* server unreachable; keep last state */ }
  }

  function setActive(page) {
    document.querySelectorAll("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.page === page));
    const p = PAGES.find((x) => x.id === page);
    $("#page-title").textContent = p ? p.title : "Not found";
    $("#page-sub").textContent = p ? p.sub : "";
    document.title = p && page !== "overview" ? `${p.title} · SCOPE-X Lab` : "SCOPE-X Lab";
  }

  const clsPill = (c) => {
    const key = (c || "untested").replace(/\s*\(.*\)/, "").replace(/\s+/g, "-").replace("violated-by-autoscaler", "violated");
    return `<span class="pill ${key}">${esc(c || "untested")}</span>`;
  };
  const statusPill = (s) => `<span class="status ${s === "done" ? "ok" : s === "running" ? "run" : s === "error" ? "bad" : ""}">${esc(s)}</span>`;

  // ------------------------------------------------------------------ Flutterzon link
  /** Flutterzon gets the same constraints as this Lab (relative to the Lab baseline) and is
   *  measured with real requests through its proxy. Server side: storefront/flutterzon_link.py. */
  const FZ_PARAM = { payment_latency_ms: "payment delay", payment_decline_pct: "payment declines", latency_ms: "checkout delay", db_max_pool_size: "DB pool" };
  const fzVal = (k) => k.param === "payment_decline_pct" ? `${k.value}%` : k.param === "db_max_pool_size" ? `${k.value}` : `+${k.value} ms`;
  function fzSpark(series, slo) {
    if (!series || series.length < 2) return "";
    const W = 160, H = 34, t0 = series[0].t, t1 = series[series.length - 1].t || t0 + 1;
    const max = Math.max(slo * 1.2, ...series.map((x) => x.ms));
    const X = (t) => ((t - t0) / Math.max(1, t1 - t0)) * W, Y = (v) => H - (Math.min(v, max) / max) * H;
    const d = series.map((x, i) => `${i ? "L" : "M"}${X(x.t).toFixed(1)},${Y(x.ms).toFixed(1)}`).join("");
    const errs = series.filter((x) => !x.ok).map((x) => `<circle cx="${X(x.t).toFixed(1)}" cy="${Y(x.ms).toFixed(1)}" r="2.5" class="e"/>`).join("");
    return `<svg class="fz-spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true"><line x1="0" x2="${W}" y1="${Y(slo).toFixed(1)}" y2="${Y(slo).toFixed(1)}" class="slo"/><path d="${d}"/>${errs}</svg>`;
  }
  async function renderFz() {
    const el = $("#fz-card");
    if (!el) return;
    let f;
    try { f = await api("/api/flutterzon"); } catch (e) { el.innerHTML = `<div class="notice bad">Flutterzon link unavailable: ${esc(e.message)}</div>`; return; }
    if (!$("#fz-card")) return;
    const slo = state.health ? state.health.slo.p95_ms : 500;
    const cls = { ok: "", warning: "warn", violated: "bad", "no data": "" };
    const tiles = f.routes.map((r) => `<div class="fz-tile ${cls[r.health] || ""}">
        <div class="fz-tile-head"><span>${esc(r.label)}</span><span class="fz-h ${esc(r.health.replace(" ", "-"))}">${esc(r.health)}</span></div>
        <b>${r.n ? (r.last_status ? Math.round(r.last_ms) + "<small>ms</small>" : "no answer") : "–"}</b>
        <div class="tiny">${r.n ? `p95 ${Math.round(r.p95_ms)} ms · err ${r.error_pct}% · n=${r.n}` : "no data"}</div>
        ${fzSpark(r.series, slo)}</div>`).join("");
    const sync = f.last_sync || {};
    const byParam = Object.fromEntries((sync.results || []).map((x) => [x.param, x]));
    const map = f.mapping.length ? f.mapping.map((k) => { const r = byParam[k.param];
        return `<li><span>${esc(k.from)}</span><span class="arrow">→</span><b>${esc(FZ_PARAM[k.param])} ${esc(fzVal(k))}</b>
          ${r ? `<span class="fz-out ${r.outcome === "refused" ? "bad" : ""}">${esc(r.outcome)}${r.error ? ": " + esc(r.error) : ""}</span>` : ""}</li>`; }).join("")
      : `<li class="muted">${f.mirroring ? "Waiting for the Lab's first config…" : "Mirroring is off: Flutterzon stays at its own baseline."}</li>`;
    const be = (f.backends || []);
    const beUp = be.filter((b) => b.up);
    const beTxt = be.length ? `${beUp.length}/${be.length} backends up` + (beUp.length ? ` · event-loop p99 ${Math.max(...beUp.map((b) => b.eventloop_lag_p99_ms || 0)).toFixed(1)} ms · DB pool ${beUp.reduce((a, b) => a + (b.db_pool_active || 0), 0)}/${beUp.reduce((a, b) => a + (b.db_pool_max || 0), 0)} in use` + (beUp.some((b) => b.db_pool_waiting) ? ` · <b class="bad-t">${beUp.reduce((a, b) => a + (b.db_pool_waiting || 0), 0)} waiting</b>` : "") : "")
      : "backend health unavailable (control API down?)";
    const L = f.load || {}, M = L.mirror || {};
    const n1 = (v) => v == null ? "–" : (+v).toFixed(1);
    let loadHtml;
    if (!L.available) loadHtml = `<div class="fz-load"><b>Load on Flutterzon:</b> <span class="muted">load generator not running (<code>make livelab-load</code>), so Lab load tests are not mirrored.</span></div>`;
    else if (L.state === "running") loadHtml = `<div class="fz-load ${L.generator_saturated ? "bad" : ""}"><b>Load on Flutterzon:</b> ${esc(L.profile)} · ${esc(L.phase || "")} ·
        requested <b>${n1(L.requested_rps)}</b> req/s (5 s avg ${n1(L.requested_rps_window_avg)}) · achieved <b>${n1(L.achieved_rps)}</b> req/s ·
        p95 ${L.p95_ms == null ? "–" : Math.round(L.p95_ms) + " ms"} · errors ${L.error_pct ?? "–"}%${L.rejected_pct ? ` · rejected ${L.rejected_pct}%` : ""} · ${Math.round(L.remaining_s || 0)} s left
        ${L.generator_saturated ? `<br><b class="bad-t">Load generator saturated: ${esc((L.generator_reasons || []).join("; "))}. Achieved numbers are not a server limit.</b>` : ""}</div>`;
    else loadHtml = `<div class="fz-load"><b>Load on Flutterzon:</b> idle <span class="muted">· Lab steady / flash / sweep tests send the same load here (ceiling ${L.max_rps ?? "–"} req/s)</span></div>`;
    if (M.note) loadHtml += `<div class="tiny">${esc(M.note)}</div>`;
    const MO = f.monitor;
    let monHtml;
    if (!MO) monHtml = `<div class="fz-load"><b>Server side (Prometheus):</b> <span class="muted">monitor not running (<code>make livelab-monitor</code>): no data.</span></div>`;
    else if (!MO.prometheus_ok) monHtml = `<div class="fz-load bad"><b>Server side (Prometheus):</b> Prometheus unreachable: no data.</div>`;
    else {
      const O = MO.overall || {}, B = MO.bottleneck || {};
      const pill = (st) => `<span class="fz-h ${esc(String(st).replace(" ", "-"))}">${esc(st)}</span>`;
      const fmt = (v) => v == null ? "–" : Math.round(v) + " ms";
      monHtml = `<div class="fz-load ${O.status === "violated" ? "bad" : ""}"><b>Server side (Prometheus):</b> ${pill(O.status)} · p95 ${fmt(O.p95_ms)} · ${O.rps ?? "–"} req/s · errors ${O.error_pct ?? "–"}% · ${O.instances_up}/${O.instances_total} instances
        <div class="fz-groups">${(MO.groups || []).map((g) => `<span class="fz-chip ${esc(g.status.replace(" ", "-"))}">${esc(g.group)} ${fmt(g.p95_ms)}</span>`).join("")}</div>
        <div class="tiny"><b>Likely bottleneck (heuristic, not a proven cause):</b> ${B.suspect ? `<b>${esc(B.suspect.replace("_", " "))}</b> · ` : ""}${esc(B.explanation || "–")}</div></div>`;
    }
    loadHtml = monHtml + loadHtml;
    if (M.error) loadHtml += `<div class="notice bad">Load not mirrored: ${esc(M.error)}</div>`;
    el.innerHTML = `
      <div class="card-head"><div><h2>Flutterzon · same constraints, live</h2>
        <div class="muted small">Real requests to the Flutterzon app every 2 s through its proxy (${esc(f.flutterzon_url)}). Lab config changes reach it within a second; Lab load tests run the same load on it.</div></div>
        <label class="check fz-toggle"><input type="checkbox" id="fz-mirror" ${f.mirroring ? "checked" : ""}/> Mirror Lab constraints &amp; load</label></div>
      ${!f.reachable ? `<div class="notice bad">Flutterzon is not answering at ${esc(f.flutterzon_url)}: no data (start it with <code>make up</code>).</div>` : ""}
      ${sync.error ? `<div class="notice bad">Constraints not applied: ${esc(sync.error)}</div>` : ""}
      <div class="fz-tiles">${tiles}</div>
      ${loadHtml}
      <div class="fz-foot"><ul class="fz-map">${map}</ul>
        <div class="tiny">${beTxt}<br>Not mirrored: ${f.not_mirrored.map((n) => `<span title="${esc(n.why)}">${esc(n.setting)}</span>`).join(", ")} (hover for why). Payment is simulated in Flutterzon.</div></div>`;
    $("#fz-mirror").addEventListener("change", async (e) => {
      e.target.disabled = true;
      try { await api("/api/flutterzon/mirror", { method: "POST", body: JSON.stringify({ enabled: e.target.checked }) }); } catch (err) { e.target.checked = !e.target.checked; }
      renderFz();
    });
  }

  // ------------------------------------------------------------------ overview
  async function overviewPage() {
    view.innerHTML = `
      <section class="card quick">
        <div class="card-head"><div><h2>Quick stats</h2><div class="muted small">Live values from the testbed (last 30 s window)</div></div></div>
        <div class="tiles" id="tiles"></div>
      </section>
      <section class="card" id="fz-card"><div class="muted small">Loading Flutterzon…</div></section>
      <div class="ov-grid">
        <section class="card">
          <div class="card-head"><div><h2>Statistics</h2><div class="muted small" id="stat-sub">Checkout p95 per offered load, latest boundary sweep</div></div>
            <div class="legend-dots"><span><i class="ok"></i>within SLO</span><span><i class="bad"></i>violates SLO</span></div></div>
          <div id="stat-chart"></div>
          <div id="stat-note" class="tiny"></div>
        </section>
        <section class="card">
          <div class="card-head"><h2>Testbed services</h2><a class="icon-btn" href="#/live" title="Configure testbed">${icon("server", 16)}</a></div>
          <div id="svc-list" class="svc-list"><div class="muted small">Loading…</div></div>
        </section>
      </div>
      <section class="card">
        <div class="card-head"><div><h2>Test runs</h2><div class="muted small">Finished runs on this server (in-memory, last 20)</div></div>
          <div class="head-actions">
            <select id="run-filter" aria-label="Filter runs"><option value="">All types</option><option>sweep</option><option>flash</option><option>steady</option><option>drop</option><option>scaling</option></select>
            <a class="btn" href="#/live">${icon("plus", 16)} New test</a></div></div>
        <div class="scroll-x" id="runs"></div>
      </section>`;
    $("#run-filter").addEventListener("change", renderRuns);
    state.repo = await api("/api/lab/repository").catch(() => state.repo || null);
    await refreshOverview();
    every(refreshOverview, 2500);
    renderFz();
    every(renderFz, 2000);
  }

  async function refreshOverview() {
    if (!$("#tiles")) return;
    const [tb, hist] = await Promise.all([api("/api/testbed").catch(() => null), api("/api/lab/history").catch(() => [])]);
    state.testbed = tb; state.history = hist;
    renderQuick(); renderServices(); renderRuns();
    await renderStats();
  }

  function renderQuick() {
    const el = $("#tiles");
    if (!el) return;
    const h = state.health, tb = state.testbed, hist = state.history || [];
    const p95 = h ? Math.max(h.store_p95_ms || 0, h.load_test_p95_ms || 0) : 0;
    const sweeps = hist.filter((x) => x.kind === "sweep" && x.result && x.result.observed_bound);
    const bound = sweeps.length ? sweeps[0].result.observed_bound.last_rps_meeting_slo : null;
    const stored = state.repo ? state.repo.constraints.length : 0;
    const alive = tb ? tb.services.filter((s) => s.alive).length : 0;
    const t = (ic, v, k, cls = "") => `<div class="tile ${cls}"><span class="ic">${icon(ic, 18)}</span><b>${v}</b><span>${k}</span></div>`;
    el.innerHTML =
      t("server", tb ? `${alive}/${tb.services.length}` : "–", "services up", tb && tb.state !== "running" ? "warn" : "") +
      t("gauge", p95 ? Math.round(p95) + "<small>ms</small>" : "–", "live p95", h && p95 > h.slo.p95_ms ? "bad" : "") +
      t("alert", h ? h.error_pct + "<small>%</small>" : "–", "error rate", h && h.error_pct > h.slo.error_pct ? "bad" : "") +
      t("target", h ? h.slo.p95_ms + "<small>ms</small>" : "–", `SLO p95 · ≤ ${h ? h.slo.error_pct : 1}% err`, "dark") +
      t("sweep", bound != null ? bound + "<small>rps</small>" : "–", "last bound meeting SLO") +
      t("repo", stored || "–", "measured constraints") +
      t("list", hist.length, "runs this session");
  }

  function renderServices() {
    const el = $("#svc-list"), tb = state.testbed;
    if (!el) return;
    if (!tb) { el.innerHTML = `<div class="muted small">Testbed unreachable.</div>`; return; }
    el.innerHTML = tb.services.map((s) => `<div class="svc-row">
        <span class="avatar">${esc(s.service.slice(0, 1).toUpperCase())}</span>
        <div><b>${esc(s.service)}</b><div class="tiny">×${s.workers} worker${s.workers === 1 ? "" : "s"} · :${s.port}${s.ready_seconds != null ? ` · ready in ${s.ready_seconds}s` : ""}</div></div>
        <span class="status ${s.alive ? "ok" : "bad"}">${s.alive ? "Running" : "Down"}</span></div>`).join("") +
      `<div class="svc-foot tiny">Testbed <b>${esc(tb.state)}</b>${tb.error ? ": " + esc(tb.error) : ""} · ${esc(tb.storage || "")}</div>`;
  }

  function renderRuns() {
    const el = $("#runs");
    if (!el) return;
    const f = $("#run-filter").value;
    const rows = (state.history || []).filter((x) => !f || x.kind === f);
    if (!rows.length) { el.innerHTML = `<div class="empty">No ${f ? f + " " : ""}runs yet. <a href="#/live">Start a test</a>.</div>`; return; }
    const outcome = (x) => {
      const r = x.result || {};
      if (r.observed_bound) return `<code>${esc(r.observed_bound.constraint)}</code>`;
      if (r.recovered !== undefined) return r.recovered ? "recovered after spike" : "did not recover";
      if (r.meets_slo !== undefined) return r.meets_slo ? "meets SLO" : "violates SLO";
      if (r.points) return `${esc(r.factor)}: ` + r.points.map((p) => `${p.value} → ${p.last_rps_meeting_slo ?? "none"}/${p.first_rps_violating_slo ?? "n.o."} rps`).join(" · ");
      if (r.arms) return r.arms.map((a) => `shield ${a.arm}: ${a.units_to_bots} to bots, ${a.oversold_units} oversold`).join(" · ");
      return x.status === "error" ? "error" : "–";
    };
    el.innerHTML = `<table class="t runs"><tr><th>Run</th><th>Type</th><th>Config</th><th>Outcome</th><th>Finished</th><th>Status</th></tr>
      ${rows.map((x) => { const c = x.config || {}; return `<tr><td><code>${esc(x.id)}</code></td><td><span class="kind">${esc(x.kind)}</span></td>
        <td class="tiny">checkout ×${c.checkout_workers ?? "–"} · inv ×${c.inventory_workers ?? "–"} · pay ${c.payment_latency_ms ?? "–"} ms · cache ${c.cache_enabled ? "on" : "off"}</td>
        <td class="small">${outcome(x)}</td><td class="tiny">${ago(x.finished_at)}</td><td>${statusPill(x.status)}</td></tr>`; }).join("")}</table>`;
  }

  async function renderStats() {
    const el = $("#stat-chart");
    if (!el) return;
    const slo = state.health ? state.health.slo.p95_ms : 500;
    const cur = state.lab.test && state.lab.test.status === "running" ? state.lab.test : null;
    let bars = [], sub, note = "";
    if (cur) {
      try { state.lab.test = await api(`/api/lab/tests/${cur.id}`); } catch { /* ignore */ }
      const s = (state.lab.test.seconds || []).slice(-30);
      bars = s.map((x) => ({ label: `${Math.round(x.t)}s`, value: x.checkout_p95_ms, tip: `${Math.round(x.checkout_p95_ms)} ms @ ${x.offered_rps} rps` }));
      sub = `Live: checkout p95 per second, ${state.lab.test.kind} test ${state.lab.test.id}`;
    } else {
      const last = (state.history || []).find((x) => x.kind === "sweep" && x.status === "done");
      if (last) {
        if (!state.sweepCache || state.sweepCache.id !== last.id) {
          try { state.sweepCache = await api(`/api/lab/tests/${last.id}`); } catch { state.sweepCache = { id: last.id, steps: [] }; }
        }
        bars = (state.sweepCache.steps || []).map((s) => ({ label: `${s.offered_rps}`, value: s.checkout_p95_ms, tip: `${Math.round(s.checkout_p95_ms)} ms · ${s.error_pct}% err` }));
        sub = `Checkout p95 per offered load (rps), sweep ${last.id}`;
        const b = last.result.observed_bound;
        note = b ? `<span class="label-chip live">${esc(LABEL())}</span> ${esc(b.constraint)} · tested ${b.tested_region.rps[0]}–${b.tested_region.rps[1]} rps` : "";
      } else sub = "No finished sweep yet. Run a boundary sweep on the Live tests page.";
    }
    if (!$("#stat-chart")) return;
    $("#stat-sub").textContent = sub;
    $("#stat-note").innerHTML = note;
    C.barChart(el, { bars: bars.map((b) => ({ ...b, color: b.value > slo ? C.css("--bad") : C.css("--ink") })), hLine: { y: slo, label: `SLO ${slo} ms` }, yUnit: " ms", height: 330, empty: "No data yet" });
  }

  // ------------------------------------------------------------------ report (viva / mentor doc)
  function latestSweepBound() {
    const sw = (state.history || []).filter((x) => x.kind === "sweep" && x.result && x.result.observed_bound);
    return sw.length ? sw[0].result.observed_bound : null;
  }
  function buildReportHtml() {
    const h = state.health || {}, slo = h.slo || { p95_ms: 500, error_pct: 1 };
    const cfg = (state.testbed && state.testbed.config) || {};
    const liveP95 = Math.round(Math.max(h.store_p95_ms || 0, h.load_test_p95_ms || 0)) || null;
    const bound = latestSweepBound();
    const cacheOn = !!cfg.cache_enabled, pool = cfg.db_pool_size ?? "–", cw = cfg.checkout_workers ?? 1;
    const now = new Date();
    const n = (v, d = "–") => (v == null || Number.isNaN(v) ? d : v);
    // worked numbers
    const pErr = 0.10, tries = 3, attempts = ((1 - Math.pow(pErr, tries)) / (1 - pErr)).toFixed(2);
    const sloP = slo.error_pct / 100, sloAtt = ((1 - Math.pow(sloP, tries)) / (1 - sloP)).toFixed(3);
    const lam = 500, hit = 0.8, lamDb = lam * (1 - hit);
    const F = (title, body) => `<section><h2>${title}</h2>${body}</section>`;
    const eq = (x) => `<div class="eq">${x}</div>`;
    const row = (a, b, c) => `<tr><td>${a}</td><td>${b}</td><td>${c}</td></tr>`;
    return `<!doctype html><html><head><meta charset="utf-8"><title>SCOPE-X — Model & Results Report</title>
<style>
  :root{color-scheme:light}
  body{font:15px/1.6 Georgia,'Times New Roman',serif;color:#1a1a1a;max-width:860px;margin:0 auto;padding:40px 28px;background:#fff}
  h1{font-size:26px;margin:0 0 2px} h2{font-size:19px;border-bottom:2px solid #333;padding-bottom:4px;margin:30px 0 10px}
  h3{font-size:15px;margin:16px 0 4px} .sub{color:#555;margin:0 0 18px}
  .eq{background:#f5f5f3;border-left:3px solid #888;padding:8px 12px;margin:8px 0;font-family:'Cambria Math','Courier New',monospace;font-size:14px;overflow-x:auto}
  table{border-collapse:collapse;width:100%;margin:10px 0;font-size:13.5px} th,td{border:1px solid #ccc;padding:5px 8px;text-align:left;vertical-align:top}
  th{background:#efefec} .muted{color:#666} .tag{display:inline-block;font-size:11px;background:#e8eefc;color:#1a3a7a;border-radius:4px;padding:1px 6px;margin-left:6px}
  .live{background:#eaf7ee;border:1px solid #bfe3c9;border-radius:6px;padding:10px 14px;margin:10px 0}
  .warn{color:#a23} ul{margin:6px 0 6px 20px} .toolbar{position:sticky;top:0;background:#fff;padding:8px 0;border-bottom:1px solid #ddd;margin-bottom:10px}
  button{font:14px serif;padding:6px 14px;border:1px solid #333;background:#333;color:#fff;border-radius:6px;cursor:pointer}
  @media print{.toolbar{display:none}body{padding:0}}
  code{background:#f0f0ee;padding:1px 4px;border-radius:3px;font-size:13px}
</style></head><body>
<div class="toolbar"><button onclick="window.print()">Print / Save as PDF</button> <span class="muted">Generated from the live testbed on ${now.toLocaleString()}</span></div>
<h1>SCOPE-X — Mathematical Model &amp; Results Report</h1>
<p class="sub">Discovering operational constraints with fewer experiments after infrastructure change. Formulas below are derived; numbers tagged <span class="tag">measured</span> come from this running local testbed, <span class="tag">model</span> from the equations.</p>

${F("1 · Three-model structure", `
  <table><tr><th>Model</th><th>What it is</th><th>In this project</th></tr>
  ${row("Mathematical", "The equations in this document: queueing, error/retry, cache, rate-limit, recovery.", "Predicts latency, throughput and failure before running anything.")}
  ${row("Computational", "Executable form of the maths plus search.", "Boundary-sweep + bisection stress agent, GP/Bayesian surrogate, Z3 constraint checking, constraint learning.")}
  ${row("Software", "The running system under test and the tooling.", "Flutterzon (Node/Mongo) behind a proxy; FastAPI control plane, load generator, Prometheus + monitor, Constraint Lab.")}
  </table>`)}

${F("2 · Formula → module map", `
  <table><tr><th>Formula / method</th><th>Module that uses it</th></tr>
  ${row("Little's law, M/M/c wait, utilisation ρ", "Mathematical Model Engine; monitor p95 / bottleneck heuristic")}
  ${row("Error probability on pool-wait timeout; retry amplification", "Control plane (request_timeout, retry_count); load generator (retry-heavy)")}
  ${row("Queue backlog growth &amp; drain", "Async order pipeline (RabbitMQ/Kafka consumers)")}
  ${row("Cache hit ratio → DB load", "Cache knob; monitor DB-time share")}
  ${row("Token bucket / admission control", "Flash-sale shield; control rate_limit &amp; admission knobs")}
  ${row("Bisection on the SLO boundary", "Stress agent / boundary sweep (Live tests)")}
  ${row("Gini / precision-recall-support", "Constraint learning (discovery)")}
  ${row("Levels^factors, Latin-hypercube / Bayesian", "Experiment design; acquisition &amp; surrogate")}
  </table>`)}

${F("3 · Queueing (latency vs load)", `
  <p>Each backend worker is a server of rate μ (req/s); with c workers and arrival rate λ:</p>
  ${eq("ρ = λ / (c·μ)   (utilisation, must be &lt; 1)")}
  ${eq("L = λ·W   (Little's law: items in system = arrival rate × time in system)")}
  ${eq("W ≈ W_q + 1/μ ,   W_q ≈ 1 / (c·μ·(1 − ρ))   (wait explodes as ρ → 1)")}
  <p>This is why p95 is flat until the knee, then rises steeply: near saturation a small λ rise multiplies W_q by 1/(1−ρ).</p>
  <div class="live"><b>This testbed</b> <span class="tag">measured</span>: checkout workers c = ${cw}, SLO p95 ≤ ${slo.p95_ms} ms, live p95 ${n(liveP95)} ms${bound ? `, last measured SLO bound ≈ <b>${n(bound.last_rps_meeting_slo)} req/s</b> (first violation at ${n(bound.first_rps_violating_slo)} req/s)` : "; run a boundary sweep to measure the bound"}.</div>`)}

${F("4 · Error rate, timeouts and retries", `
  <p>A request fails when its wait for a resource (e.g. a DB pool slot) exceeds the timeout. If a single try fails with probability p and a client retries up to N tries, the expected attempts per user request is a geometric sum:</p>
  ${eq("E[attempts] = (1 − p^N) / (1 − p)     and     effective load λ_eff = λ · E[attempts]")}
  <p><span class="tag">model</span> Worked: p = ${(pErr*100)}%, N = ${tries} ⇒ E[attempts] = <b>${attempts}</b> (so retries add ~${Math.round((attempts-1)*100)}% load). At this testbed's SLO error limit p = ${slo.error_pct}% ⇒ E[attempts] = ${sloAtt}.</p>
  <p class="warn">Danger: retries during overload raise λ_eff, which raises p, which triggers more retries — a positive feedback loop (see §8). Keep N small and add backoff.</p>`)}

${F("5 · Message-queue backlog (async orders)", `
  <p>With arrival rate λ into a topic and total consumer capacity C (msg/s):</p>
  ${eq("backlog growth rate = λ − C      (grows while λ &gt; C)")}
  ${eq("time to drain B = B / (C − λ)     (only once λ &lt; C)")}
  <p><span class="tag">model</span> Worked: λ = 200, C = 150 ⇒ backlog grows 50/s; cut load to λ = 100 and a 3000-message backlog drains in 3000/(150−100) = 60 s.</p>`)}

${F("6 · Cache maths", `
  <p>With hit ratio h, only misses reach the database:</p>
  ${eq("λ_db = λ · (1 − h)")}
  <p><span class="tag">model</span> Worked: λ = ${lam} req/s, h = ${hit*100}% ⇒ λ_db = <b>${lamDb} req/s</b> on the database. If the cache fails (h → 0) the DB load jumps 5×, which is why cache loss is a classic trigger of metastable collapse.</p>
  <div class="live"><b>This testbed</b> <span class="tag">measured</span>: product cache is <b>${cacheOn ? "ON" : "OFF"}</b>, DB pool size ${pool}. ${cacheOn ? "With the cache off the same traffic hits the DB directly." : "Cache is off, so every read reaches MongoDB."}</div>`)}

${F("7 · Rate limiting &amp; admission control", `
  <p>A token bucket refills r tokens/s up to capacity b; each request spends one token:</p>
  ${eq("accepted rate ≈ min(λ, r) ,   instantaneous burst absorbed ≤ b")}
  <p>Admission control caps concurrency at K with a bounded queue of size Q; arrivals beyond K+Q are rejected fast (shed load) rather than queued forever — this bounds W_q and protects the SLO at the cost of some rejections.</p>`)}

${F("8 · Recovery time &amp; metastable failure", `
  <p>After an overload trigger is removed, the system recovers only if the effective load has dropped below capacity:</p>
  ${eq("recovery time ≈ B / (μ_eff − λ_eff) ,   requires λ_eff &lt; μ_eff")}
  <p>A <b>metastable failure</b> is when the system stays overloaded <i>after</i> the trigger is gone: retries (λ_eff = λ·E[attempts]) and a cold cache (λ_db up) keep λ_eff above capacity, so the queue never drains. Breaking it needs load shedding (admission control), stopping retries, or warming the cache — not just removing the original spike.</p>`)}

${F("9 · Experiment design", `
  <p>A full factorial over F factors at L levels each needs L<sup>F</sup> runs:</p>
  ${eq("runs = L^F     e.g. 4^5 = 1024 experiments")}
  <p>SCOPE-X avoids this: Latin-hypercube sampling plus a Bayesian surrogate (GP) and active acquisition find the SLO boundary in far fewer runs, which is the project's core claim — <i>fewer experiments than full rediscovery after each infrastructure change</i>.</p>`)}

${F("10 · When the model is wrong", `
  <ul>
    <li>Plot measured vs predicted p95; systematic gaps mean an assumption is off.</li>
    <li>M/M/c assumes exponential, independent service times — check with the real latency histogram.</li>
    <li>ρ &lt; 1 must hold; above it the formulas diverge (and so does the system).</li>
    <li>Linearity (e.g. cost = r + 0.05·c) is an assumption to validate, not a given — see the symbols table.</li>
  </ul>`)}

${F("11 · Symbols", `
  <table><tr><th>Symbol</th><th>Meaning</th><th>Unit</th></tr>
  ${row("λ", "Arrival rate", "req/s")} ${row("μ", "Service rate per worker", "req/s")} ${row("c", "Workers / replicas", "count")}
  ${row("ρ", "Utilisation λ/(cμ)", "–")} ${row("W, W_q", "Time in system, queue wait", "s")} ${row("L", "Items in system", "count")}
  ${row("h", "Cache hit ratio", "0–1")} ${row("λ_db", "Load reaching the DB", "req/s")} ${row("p", "Single-try failure probability", "0–1")}
  ${row("N", "Max tries (1 + retries)", "count")} ${row("λ_eff", "Effective load with retries", "req/s")} ${row("r, b", "Token refill rate, bucket size", "tok/s, tok")}
  ${row("C, B", "Consumer capacity, backlog", "msg/s, msg")} ${row("K, Q", "Admission concurrency, queue size", "count")}
  </table>`)}

<p class="muted" style="margin-top:28px;border-top:1px solid #ccc;padding-top:10px">SCOPE-X · SLO p95 ≤ ${slo.p95_ms} ms, errors ≤ ${slo.error_pct}%. Testbed: ${(state.testbed && state.testbed.storage) || "local"}. Formulas are derived models; live figures are measured on this machine and will vary.</p>
</body></html>`;
  }
  function openReport() {
    const w = window.open("", "_blank");
    if (!w) { alert("Allow pop-ups to open the report."); return; }
    w.document.open(); w.document.write(buildReportHtml()); w.document.close();
  }

  // ------------------------------------------------------------------ lab pages (unchanged logic)
  function labPage(fn) {
    view.innerHTML = `<div id="lab-body"></div>`;
    return fn();
  }

  // ---- live
  async function liveTab() {
    const body = $("#lab-body");
    const tb = await api("/api/testbed");
    const cfg = tb.config;
    body.innerHTML = `
      <div class="lab-grid">
        <div class="stack">
          <div class="panel controls">
            <h3>Testbed config <span class="label-chip live">${esc(LABEL())}</span></h3>
            <div class="tiny" style="margin-bottom:10px">Apply = reset to a clean baseline and relaunch all six services with these settings. ${esc(tb.storage)}. Payment latency, failure rate and order delay are also applied to Flutterzon (see the Flutterzon panel).</div>
            ${slider("checkout_workers", "Checkout workers (replicas)", 1, 8, 1, cfg.checkout_workers)}
            ${slider("inventory_workers", "Inventory workers", 1, 4, 1, cfg.inventory_workers)}
            ${slider("payment_latency_ms", "Payment latency (ms)", 0, 1000, 25, cfg.payment_latency_ms)}
            ${slider("payment_failure_rate", "Payment failure rate", 0, 0.2, 0.01, cfg.payment_failure_rate)}
            ${slider("order_delay_ms", "Order processing delay (ms)", 0, 500, 10, cfg.order_delay_ms)}
            <label class="check"><input type="checkbox" id="cache_enabled" ${cfg.cache_enabled ? "checked" : ""}/> Product cache enabled</label>
            <button class="btn" id="apply" style="width:100%">Apply & reset baseline</button>
            <div id="tb-status"></div>
          </div>
          <div class="panel controls">
            <h3>SLO (configurable defaults)</h3>
            <div style="display:flex;gap:8px"><div class="field" style="flex:1"><label>p95 ≤ (ms)</label><input id="slo-p95" type="number" value="${state.health ? state.health.slo.p95_ms : 500}"/></div>
            <div class="field" style="flex:1"><label>errors ≤ (%)</label><input id="slo-err" type="number" step="0.1" value="${state.health ? state.health.slo.error_pct : 1}"/></div></div>
            <button class="btn secondary" id="slo-save" style="width:100%">Save SLO</button>
          </div>
          <div class="panel controls">
            <h3>Report</h3>
            <div class="tiny" style="margin-bottom:10px">A document for your viva / mentor: the three-model structure and the SCOPE-X formulas (queues, errors &amp; retries, cache, rate limiting, recovery), a symbols table and experiment-design maths — with this testbed's current numbers plugged in as a worked example. Opens in a new tab to print or save as PDF.</div>
            <button class="btn" id="gen-report" style="width:100%">📄 Generate model &amp; results report</button>
          </div>
          <div class="panel controls">
            <h3>Run a constraint test</h3>
            <div class="field"><label>Test</label><select id="t-kind">
              <option value="sweep">Boundary sweep (find the SLO bound)</option>
              <option value="flash">Flash sale (spike, then recovery)</option>
              <option value="steady">Steady load</option></select></div>
            <div id="t-params"></div>
            ${slider("checkout_share", "Share of checkouts (rest = browsing)", 0, 1, 0.05, 0.5)}
            <div style="display:flex;gap:8px"><button class="btn" id="t-run" style="flex:1">Run test</button><button class="btn danger" id="t-cancel" disabled>Stop</button></div>
          </div>
        </div>
        <div class="stack">
          <div class="panel" id="fz-card"><div class="muted small">Loading Flutterzon…</div></div>
          <div class="kpis" id="t-kpis">${kpi("–", "checkout p95 (last s)")}${kpi("–", "error rate")}${kpi("–", "offered rps")}${kpi("–", "in-flight")}</div>
          <div class="panel"><h3>Latest result per experiment type <span class="label-chip live">${esc(LABEL())}</span></h3>
            <div class="tiny" style="margin-bottom:10px">Most recent finished run of each type on this server, at the testbed config it ran with. “Run again” loads that type into the test form.</div>
            <div id="t-types" class="type-grid"></div></div>
          <div class="panel"><h3>Live per-second telemetry</h3><div id="t-legend"></div><div id="t-chart"></div></div>
          <div class="panel"><h3>Result</h3><div id="t-result" class="small muted">Run a test to see the observed constraint.</div></div>
          <div class="panel"><h3>How the constraint changes across configs</h3>
            <div class="tiny" style="margin-bottom:8px">Every finished sweep on this server. Re-run the sweep after changing workers, payment latency or cache to see the bound shift.</div>
            <div id="t-history" class="scroll-x"></div></div>
        </div>
      </div>`;
    bindSliders(body);
    renderParams();
    renderFz();
    every(renderFz, 2000);
    $("#t-kind").addEventListener("change", renderParams);
    renderTbStatus(tb);
    $("#gen-report").addEventListener("click", () => openReport());
    $("#apply").addEventListener("click", async (e) => {
      e.target.disabled = true; e.target.textContent = "Resetting & relaunching…";
      const conf = Object.fromEntries(["checkout_workers", "inventory_workers", "payment_latency_ms", "payment_failure_rate", "order_delay_ms"].map((k) => [k, +$("#" + k).value]));
      conf.cache_enabled = $("#cache_enabled").checked;
      try { renderTbStatus(await api("/api/testbed/apply", { method: "POST", body: JSON.stringify(conf) })); setTimeout(renderFz, 800); }
      catch (err) { $("#tb-status").innerHTML = `<div class="notice bad">${esc(err.message)}</div>`; }
      e.target.disabled = false; e.target.textContent = "Apply & reset baseline";
    });
    $("#slo-save").addEventListener("click", async () => {
      await api("/api/lab/slo", { method: "POST", body: JSON.stringify({ p95_ms: +$("#slo-p95").value, error_pct: +$("#slo-err").value }) });
      pollHealth();
    });
    $("#t-run").addEventListener("click", startTest);
    $("#t-cancel").addEventListener("click", async () => { if (state.lab.test) await api(`/api/lab/tests/${state.lab.test.id}/cancel`, { method: "POST" }); });
    renderHistory();
    renderTypes();
    if (state.lab.test) { renderTest(state.lab.test); if (state.lab.test.status === "running") pollTest(); }
    else drawLive({ seconds: [] });
  }

  // ---- latest values per experiment type
  const TYPES = [
    { kind: "sweep", name: "Boundary sweep", what: "Steps offered load up until the SLO breaks" },
    { kind: "flash", name: "Flash sale", what: "Baseline → spike → baseline; checks recovery" },
    { kind: "steady", name: "Steady load", what: "Constant offered load for a fixed duration" },
    { kind: "drop", name: "Drop test", what: "Limited-stock drop, shield off vs on" },
  ];
  async function renderTypes() {
    const el = $("#t-types");
    if (!el) return;
    const hist = await api("/api/lab/history").catch(() => []);
    state.typeCache = state.typeCache || {};
    const latest = {};
    for (const T of TYPES) {
      const h = hist.find((x) => x.kind === T.kind && x.status === "done");
      if (!h) continue;
      if (!state.typeCache[h.id]) { try { state.typeCache[h.id] = await api(`/api/lab/tests/${h.id}`); } catch { state.typeCache[h.id] = { ...h, steps: [], params: {} }; } }
      latest[T.kind] = { h, t: state.typeCache[h.id] };
    }
    if (!$("#t-types")) return;
    const slo = state.health ? state.health.slo : { p95_ms: 500, error_pct: 1 };
    const v = (label, value, bad) => `<div class="tv"><span>${label}</span><b class="${bad === true ? "bad" : bad === false ? "ok" : ""}">${value ?? "–"}</b></div>`;
    const ms = (x) => (x == null ? "–" : Math.round(x) + " ms");
    const cfgLine = (c) => c ? `checkout ×${c.checkout_workers} · inv ×${c.inventory_workers} · pay ${c.payment_latency_ms} ms · cache ${c.cache_enabled ? "on" : "off"}` : "";
    const body = (kind, { h, t }) => {
      const r = h.result || {}, st = t.steps || [], p = t.params || {};
      if (kind === "sweep") {
        const b = r.observed_bound || {};
        const worst = st.length ? Math.max(...st.map((s) => s.checkout_p95_ms)) : null;
        return v("last rps meeting SLO", b.last_rps_meeting_slo != null ? b.last_rps_meeting_slo + " rps" : "none", b.last_rps_meeting_slo == null) +
          v("first rps violating SLO", b.first_rps_violating_slo != null ? b.first_rps_violating_slo + " rps" : "none seen", b.first_rps_violating_slo != null) +
          v("tested region", b.tested_region ? `${b.tested_region.rps[0]}–${b.tested_region.rps[1]} rps` : "–") +
          v("levels · s/level", `${st.length} · ${p.step_seconds ?? "–"} s`) +
          v("worst checkout p95", ms(worst), worst != null && worst > slo.p95_ms) +
          v("client-saturated steps", (b.client_saturated_steps || []).length ? b.client_saturated_steps.join(", ") + " rps" : "none") +
          `<div class="tconstraint"><code>${esc(b.constraint || "")}</code></div>`;
      }
      if (kind === "flash") {
        const ph = r.phases || {};
        const f = (k) => ph[k] || st.find((s) => s.phase === k) || {};
        const b = f("before"), sp = f("spike"), a = f("after");
        return v("baseline → spike", `${p.base_rps ?? b.offered_rps} → ${p.peak_rps ?? sp.offered_rps} rps`) +
          v("spike duration", (p.duration ?? "–") + " s") +
          v("p95 before", ms(b.checkout_p95_ms), b.checkout_p95_ms > slo.p95_ms) +
          v("p95 during spike", ms(sp.checkout_p95_ms), sp.checkout_p95_ms > slo.p95_ms) +
          v("p95 after", ms(a.checkout_p95_ms), a.checkout_p95_ms > slo.p95_ms) +
          v("errors during spike", sp.error_pct != null ? sp.error_pct + "%" : "–", sp.error_pct > slo.error_pct) +
          v("achieved during spike", sp.achieved_rps != null ? sp.achieved_rps + " rps" : "–") +
          v("recovered", r.recovered === undefined ? "–" : r.recovered ? "yes" : "no", r.recovered === undefined ? undefined : !r.recovered);
      }
      if (kind === "steady") {
        const s = st[0] || {};
        return v("offered → achieved", `${s.offered_rps ?? p.rps} → ${s.achieved_rps ?? "–"} rps`) +
          v("duration", (p.duration ?? "–") + " s") +
          v("checkout p50", ms(s.checkout_p50_ms)) +
          v("checkout p95", ms(s.checkout_p95_ms), s.checkout_p95_ms > slo.p95_ms) +
          v("browse p95", ms(s.browse_p95_ms)) +
          v("error rate", s.error_pct != null ? s.error_pct + "%" : "–", s.error_pct > slo.error_pct) +
          v("meets SLO", r.meets_slo === undefined ? "–" : r.meets_slo ? "yes" : "no", r.meets_slo === undefined ? undefined : !r.meets_slo);
      }
      const A = r.arms || [];
      const both = (f) => A.map((a) => `${a.arm}: ${f(a)}`).join(" · ");
      return v("stock · humans · bots", r.params ? `${r.params.stock} · ${r.params.humans} · ${r.params.bots}` : "–") +
        v("units to bots", both((a) => `${a.units_to_bots} (${a.bot_share_pct}%)`)) +
        v("oversold units", both((a) => a.oversold_units)) +
        v("humans who got one", both((a) => a.human_success_pct + "%")) +
        v("human checkout p95", both((a) => ms(a.human_checkout_p95_ms))) +
        v("server errors", both((a) => a.server_error_pct + "%")) +
        v("max queue", both((a) => a.max_queue));
    };
    el.innerHTML = TYPES.map((T) => {
      const L = latest[T.kind];
      return `<div class="type-card">
        <div class="type-top"><div><b>${T.name}</b><div class="tiny">${T.what}</div></div>
          ${L ? `<span class="tiny">${L.h.id} · ${ago(L.h.finished_at)}</span>` : `<span class="status">not run</span>`}</div>
        ${L ? `<div class="tvals">${body(T.kind, L)}</div><div class="tiny tcfg">${cfgLine(L.h.config || (L.t.result || {}).testbed_config)}</div>`
            : `<div class="empty small">No finished ${T.name.toLowerCase()} yet.</div>`}
        <button class="btn secondary" data-run-type="${T.kind}">${L ? "Run again" : "Set up this test"}</button></div>`;
    }).join("");
    el.querySelectorAll("[data-run-type]").forEach((b) => b.addEventListener("click", () => {
      const k = b.dataset.runType;
      if (k === "drop") { location.hash = "#/shield"; return; }
      $("#t-kind").value = k; renderParams();
      $("#t-kind").scrollIntoView({ behavior: "smooth", block: "center" });
    }));
  }

  function slider(id, label, min, max, step, value) {
    return `<div class="field"><span><label for="${id}">${label}</label><b id="${id}-v">${value}</b></span>
      <input type="range" id="${id}" min="${min}" max="${max}" step="${step}" value="${value}"/></div>`;
  }
  function bindSliders(root, onChange) {
    root.querySelectorAll('input[type="range"]').forEach((r) => r.addEventListener("input", () => {
      $("#" + r.id + "-v").textContent = r.value;
      if (onChange) onChange();
    }));
  }
  const kpi = (v, k, color) => `<div class="kpi"><div class="v" style="${color ? "color:" + color : ""}">${v}</div><div class="k">${k}</div></div>`;

  function renderParams() {
    const kind = $("#t-kind").value;
    const p = $("#t-params");
    if (kind === "sweep") p.innerHTML = `<div class="field"><label>Offered rps levels</label><input id="p-levels" value="25, 50, 100, 200, 300, 450"/></div>
      ${slider("p-step", "Seconds per level", 3, 20, 1, 5)}`;
    else if (kind === "flash") p.innerHTML = `${slider("p-base", "Baseline rps", 1, 100, 1, 10)}${slider("p-peak", "Spike rps", 10, 800, 10, 300)}${slider("p-dur", "Spike seconds", 3, 30, 1, 8)}`;
    else p.innerHTML = `${slider("p-rps", "Offered rps", 1, 800, 1, 50)}${slider("p-dur", "Duration (s)", 3, 60, 1, 15)}`;
    bindSliders(p);
  }

  function renderTbStatus(tb) {
    $("#tb-status").innerHTML = `<div class="notice small ${tb.state === "running" ? "good" : tb.state === "error" ? "bad" : ""}">Testbed <b>${tb.state}</b>${tb.error ? ": " + esc(tb.error) : ""}</div>
      <div class="svc">${tb.services.map((s) => `<div>${s.alive ? "🟢" : "⚪"} ${s.service} ×${s.workers}<br><span class="tiny">${s.ready_seconds !== null ? "ready in " + s.ready_seconds + "s" : ":" + s.port}</span></div>`).join("")}</div>`;
  }

  async function startTest() {
    const kind = $("#t-kind").value;
    const share = +$("#checkout_share").value;
    let params;
    if (kind === "sweep") params = { levels: $("#p-levels").value.split(/[,\s]+/).filter(Boolean).map(Number), step_seconds: +$("#p-step").value };
    else if (kind === "flash") params = { base_rps: +$("#p-base").value, peak_rps: +$("#p-peak").value, duration: +$("#p-dur").value };
    else params = { rps: +$("#p-rps").value, duration: +$("#p-dur").value };
    params.checkout_share = share;
    try {
      state.lab.test = await api("/api/lab/tests", { method: "POST", body: JSON.stringify({ kind, params }) });
      $("#t-run").disabled = true; $("#t-cancel").disabled = false;
      $("#t-result").innerHTML = `<span class="muted">Running…</span>`;
      pollTest();
    } catch (err) { $("#t-result").innerHTML = `<div class="notice bad">${esc(err.message)}</div>`; }
  }

  function pollTest() {
    clearInterval(state.lab.poll);
    state.lab.poll = setInterval(async () => {
      if (!state.lab.test) return;
      const t = await api(`/api/lab/tests/${state.lab.test.id}`);
      state.lab.test = t;
      if (!$("#t-chart")) { if (t.status !== "running") clearInterval(state.lab.poll); return; }
      renderTest(t);
      if (t.status !== "running") { clearInterval(state.lab.poll); renderHistory(); renderTypes(); pollHealth(); }
    }, 1000);
  }

  function drawLive(t) {
    const slo = state.health ? state.health.slo.p95_ms : 500;
    const s = t.seconds || [];
    const series = [
      { name: "checkout p95 (ms)", color: C.css("--s1"), points: s.filter((x) => x.checkout_p95_ms > 0).map((x) => [x.t, x.checkout_p95_ms]) },
      { name: "browse p95 (ms)", color: C.css("--s3"), points: s.filter((x) => x.browse_p95_ms > 0).map((x) => [x.t, x.browse_p95_ms]) },
      { name: "offered rps", color: C.css("--s2"), points: s.map((x) => [x.t, x.offered_rps]), dash: true },
    ];
    C.legend($("#t-legend"), [...series.map((x) => ({ name: x.name, color: x.color, dash: x.dash })), { name: `SLO p95 ${slo} ms`, color: C.css("--bad"), dash: true }]);
    C.lineChart($("#t-chart"), { series, xLabel: "seconds", yLabel: "ms · rps (log)", logY: true, hLines: [{ y: slo, label: "SLO" }], empty: "Run a test to stream per-second telemetry" });
  }

  function renderTest(t) {
    $("#t-run").disabled = t.status === "running"; $("#t-cancel").disabled = t.status !== "running";
    const last = t.seconds[t.seconds.length - 1];
    const slo = state.health ? state.health.slo : { p95_ms: 500, error_pct: 1 };
    if (last) {
      $("#t-kpis").innerHTML = kpi(Math.round(last.checkout_p95_ms) + " ms", "checkout p95 (last s)", last.checkout_p95_ms > slo.p95_ms ? "var(--bad)" : "") +
        kpi(last.error_pct + "%", "error rate", last.error_pct > slo.error_pct ? "var(--bad)" : "") + kpi(last.offered_rps, "offered rps") + kpi(last.inflight, "in-flight");
    }
    drawLive(t);
    if (t.status === "running") return;
    if (t.status === "error") { $("#t-result").innerHTML = `<div class="notice bad">${esc(t.error)}</div>`; return; }
    const r = t.result;
    const rows = t.steps.map((s) => `<tr><td>${s.phase || s.offered_rps}</td><td>${s.offered_rps}</td><td>${s.achieved_rps}</td><td>${s.checkout_p50_ms}</td><td><b>${s.checkout_p95_ms}</b></td><td>${s.error_pct}%</td>
      <td>${s.client_saturated ? "⚠️ client" : s.server_throughput_below_offered ? "server < offered" : "ok"}</td><td>${s.meets_slo === undefined ? "" : s.meets_slo ? clsPill("valid") : '<span class="pill fires">violates</span>'}</td></tr>`).join("");
    let head = "";
    if (r.observed_bound) {
      head = `<div class="notice ${r.observed_bound.first_rps_violating_slo ? "" : "good"}"><span class="label-chip live">${esc(LABEL())}</span><br><b>Observed constraint:</b> <code>${esc(r.observed_bound.constraint)}</code>
        <div class="tiny">Tested region: ${esc(JSON.stringify(r.observed_bound.tested_region))}${r.aborted ? ` · abort condition: ${esc(r.aborted)}` : ""}</div></div>`;
    } else if (r.recovered !== undefined) {
      head = `<div class="notice ${r.recovered ? "good" : "bad"}">Recovery after spike: <b>${r.recovered ? "recovered to baseline" : "did not recover within 8 s"}</b></div>`;
    } else if (r.meets_slo !== undefined) {
      head = `<div class="notice ${r.meets_slo ? "good" : "bad"}">Steady load ${r.meets_slo ? "meets" : "violates"} the SLO.</div>`;
    }
    $("#t-result").innerHTML = head + `<div class="scroll-x"><table class="t"><tr><th>step</th><th>offered</th><th>achieved</th><th>p50 ms</th><th>p95 ms</th><th>errors</th><th>validity</th><th>SLO</th></tr>${rows}</table></div>
      <div class="tiny" style="margin-top:6px">“⚠️ client” = the load generator could not send at the requested rate, so that step measures the generator as much as the store.</div>`;
  }

  async function renderHistory() {
    const el = $("#t-history");
    if (!el) return;
    const h = (await api("/api/lab/history")).filter((x) => x.kind === "sweep" && x.result.observed_bound);
    if (!h.length) { el.innerHTML = `<span class="small muted">No sweeps yet.</span>`; return; }
    el.innerHTML = `<table class="t"><tr><th>checkout ×</th><th>inventory ×</th><th>payment ms</th><th>fail rate</th><th>cache</th><th>last rps OK</th><th>first rps ✗</th></tr>
      ${h.map((x) => { const c = x.config, b = x.result.observed_bound; return `<tr><td>${c.checkout_workers}</td><td>${c.inventory_workers}</td><td>${c.payment_latency_ms}</td><td>${c.payment_failure_rate}</td><td>${c.cache_enabled ? "on" : "off"}</td><td><b>${b.last_rps_meeting_slo ?? "–"}</b></td><td>${b.first_rps_violating_slo ?? "none seen"}</td></tr>`; }).join("")}</table>`;
  }

  // ---- what-if on the real testbed (scaling experiment)
  const FACTORS = {
    checkout_workers: { label: "Checkout workers", int: true, preset: "1, 2, 4", unit: "", fmt: (v) => `×${v}` },
    inventory_workers: { label: "Inventory workers", int: true, preset: "1, 2, 4", unit: "", fmt: (v) => `×${v}` },
    payment_latency_ms: { label: "Payment latency (ms)", preset: "50, 200, 400", unit: " ms", fmt: (v) => `${v} ms` },
    payment_failure_rate: { label: "Payment failure rate", preset: "0, 0.01, 0.05", unit: "", fmt: (v) => `${v}` },
    order_delay_ms: { label: "Order delay (ms)", preset: "0, 100, 300", unit: " ms", fmt: (v) => `${v} ms` },
    cache_enabled: { label: "Product cache (1 = on, 0 = off)", int: true, preset: "1, 0", unit: "", fmt: (v) => (+v ? "cache on" : "cache off") },
    db_pool_size: { label: "DB pool size", int: true, preset: "5, 10, 40", unit: "", fmt: (v) => `pool ${v}` },
  };
  const BASE_KNOBS = [
    ["checkout_workers", "Checkout workers", 1, 8, 1], ["inventory_workers", "Inventory workers", 1, 4, 1],
    ["payment_latency_ms", "Payment latency (ms)", 0, 1000, 25], ["payment_failure_rate", "Payment failure rate", 0, 0.2, 0.01],
    ["order_delay_ms", "Order delay (ms)", 0, 500, 10], ["db_pool_size", "DB pool size", 1, 100, 1],
  ];
  const SERIES = ["--s1", "--s2", "--s3", "--s4", "--accent", "--ink-2"];

  async function modelTab() {
    const body = $("#lab-body");
    const tb = await api("/api/testbed");
    const cfg = tb.config;
    const factor = state.lab.scaleFactor || "checkout_workers";
    body.innerHTML = `
      <div class="notice small"><span class="label-chip live">${esc(LABEL())}</span> Every value is a real run: the testbed is reset with that config, then a real boundary sweep is sent through the six services. No model and no stored JSON is used. Limits: one machine, “workers” are local processes (not Kubernetes pods), and CPU/memory limits can't be set locally, so they aren't offered.</div>
      <div class="lab-grid">
        <div class="stack">
          <div class="panel controls">
            <h3>1 · What to change</h3>
            <div class="field"><label for="s-factor">Factor</label><select id="s-factor">${Object.entries(FACTORS).map(([k, f]) => `<option value="${k}" ${k === factor ? "selected" : ""}>${f.label}</option>`).join("")}</select></div>
            <div class="field"><label for="s-values">Values to test (2–6, first = baseline)</label><input id="s-values" value="${esc(state.lab.scaleValues || FACTORS[factor].preset)}"/></div>
          </div>
          <div class="panel controls">
            <h3>2 · Everything else (held fixed)</h3>
            <div id="s-base">${BASE_KNOBS.map(([k, l, mn, mx, st]) => slider("b-" + k, l, mn, mx, st, cfg[k])).join("")}
              <label class="check"><input type="checkbox" id="b-cache_enabled" ${cfg.cache_enabled ? "checked" : ""}/> Product cache enabled</label></div>
          </div>
          <div class="panel controls">
            <h3>3 · Sweep at each value</h3>
            <div class="field"><label for="s-levels">Offered rps levels</label><input id="s-levels" value="50, 100, 150, 200, 250, 300, 350, 400"/></div>
            ${slider("s-step", "Seconds per level", 3, 20, 1, 5)}
            ${slider("s-share", "Share of checkouts (rest = browsing)", 0, 1, 0.05, 0.5)}
            <div class="tiny" id="s-eta"></div>
            <div style="display:flex;gap:8px"><button class="btn" id="s-run" style="flex:1">Run on real testbed</button><button class="btn danger" id="s-cancel" disabled>Stop</button></div>
            <div id="s-msg"></div>
          </div>
        </div>
        <div class="stack">
          <div class="kpis" id="s-kpis"></div>
          <div class="panel"><h3>Measured SLO bound vs <span id="s-fname"></span></h3>
            <div class="tiny">Highest offered load that met the SLO, and the first that broke it, at each value. A missing “first broken” point means no violation was seen up to the highest load tested.</div>
            <div id="s-legend1"></div><div id="s-bound"></div></div>
          <div class="panel"><h3>Checkout p95 vs offered load, one line per value</h3><div id="s-legend2"></div><div id="s-curves"></div></div>
          <div class="panel"><h3>Live: per-second checkout p95 while the experiment runs</h3><div id="s-legend3"></div><div id="s-live"></div></div>
          <div class="panel"><h3>Results</h3><div id="s-table" class="small muted">Run an experiment to see measured bounds.</div></div>
        </div>
      </div>`;
    bindSliders(body, eta);
    const fsel = $("#s-factor");
    const lockBase = () => {
      const f = fsel.value;
      $("#s-fname").textContent = FACTORS[f].label.toLowerCase();
      BASE_KNOBS.forEach(([k]) => { $("#b-" + k).disabled = k === f; });
      $("#b-cache_enabled").disabled = f === "cache_enabled";
    };
    fsel.addEventListener("change", () => { state.lab.scaleFactor = fsel.value; $("#s-values").value = FACTORS[fsel.value].preset; lockBase(); eta(); });
    ["#s-values", "#s-levels"].forEach((id) => $(id).addEventListener("input", eta));
    $("#s-run").addEventListener("click", startScaling);
    $("#s-cancel").addEventListener("click", async () => { if (state.lab.scale) await api(`/api/lab/tests/${state.lab.scale.id}/cancel`, { method: "POST" }); });
    lockBase(); eta();
    if (!state.lab.scale) {
      const last = (await api("/api/lab/history").catch(() => [])).find((x) => x.kind === "scaling");
      if (last) { try { state.lab.scale = await api(`/api/lab/tests/${last.id}`); } catch { state.lab.scale = { ...last, seconds: [], params: { factor: last.result.factor, values: [] } }; } }
    }
    renderScaling(state.lab.scale);
    every(async () => {
      if (!state.lab.scale || state.lab.scale.status !== "running") return;
      try { state.lab.scale = await api(`/api/lab/tests/${state.lab.scale.id}`); }
      catch (err) {
        if (err.status === 404) { // server restarted: the run is gone from memory
          state.lab.scale = { ...state.lab.scale, status: "lost", result: { ...(state.lab.scale.result || {}), current: null } };
          renderScaling(state.lab.scale);
          $("#s-msg").innerHTML = `<div class="notice bad small">The server restarted while this experiment was running, so it was interrupted. Sweeps that finished are still saved in data/experiments.</div>`;
        }
        return;
      }
      renderScaling(state.lab.scale);
      if (state.lab.scale.status !== "running") pollHealth();
    }, 1500);
  }

  const nums = (s) => s.split(/[,\s]+/).filter(Boolean).map(Number).filter((x) => isFinite(x));
  function eta() {
    if (!$("#s-eta")) return;
    const v = nums($("#s-values").value).length, l = nums($("#s-levels").value).length, s = +$("#s-step").value;
    const sec = v * (l * s + 8) + 8;
    $("#s-eta").textContent = `${v} values × ${l} levels × ${s} s + resets ≈ ${Math.ceil(sec / 60)} min. Other tests are blocked while it runs; the starting config is restored at the end.`;
  }

  async function startScaling() {
    const base = Object.fromEntries(BASE_KNOBS.map(([k]) => [k, +$("#b-" + k).value]));
    base.cache_enabled = $("#b-cache_enabled").checked;
    const params = { factor: $("#s-factor").value, values: nums($("#s-values").value), base, levels: nums($("#s-levels").value), step_seconds: +$("#s-step").value, checkout_share: +$("#s-share").value };
    state.lab.scaleValues = $("#s-values").value;
    try {
      state.lab.scale = await api("/api/lab/tests", { method: "POST", body: JSON.stringify({ kind: "scaling", params }) });
      $("#s-msg").innerHTML = "";
      renderScaling(state.lab.scale);
    } catch (err) { $("#s-msg").innerHTML = `<div class="notice bad small">${esc(err.message)}</div>`; }
  }

  function renderScaling(t) {
    if (!$("#s-kpis")) return;
    const running = !!t && t.status === "running";
    $("#s-run").disabled = running; $("#s-cancel").disabled = !running;
    const slo = state.health ? state.health.slo : { p95_ms: 500, error_pct: 1 };
    const r = (t && t.result) || {}, pts = r.points || [];
    const f = FACTORS[(t && t.params && t.params.factor) || r.factor || $("#s-factor").value];
    const values = (t && t.params && t.params.values) || pts.map((p) => p.value);
    const cur = r.current;
    const last = t && t.seconds && t.seconds.length ? t.seconds[t.seconds.length - 1] : null;
    $("#s-kpis").innerHTML =
      kpi(t ? `${pts.length}/${values.length || "–"}` : "–", "values measured") +
      kpi(cur ? esc(f.fmt(cur.value)) : t ? esc(t.status) : "idle", cur ? cur.phase : "status", running ? "var(--s1)" : "") +
      kpi(running && last ? last.offered_rps : "–", "offered rps now") +
      kpi(running && last ? Math.round(last.checkout_p95_ms) + " ms" : "–", "checkout p95 now", running && last && last.checkout_p95_ms > slo.p95_ms ? "var(--bad)" : "");
    // bound vs factor
    const xs = (p) => +p.value;
    C.legend($("#s-legend1"), [{ name: "last rps meeting SLO", color: C.css("--good") }, { name: "first rps violating SLO", color: C.css("--bad") }]);
    C.lineChart($("#s-bound"), {
      series: [
        { name: "last rps meeting SLO", color: C.css("--good"), markers: true, points: pts.filter((p) => p.last_rps_meeting_slo != null).map((p) => [xs(p), p.last_rps_meeting_slo]) },
        { name: "first rps violating SLO", color: C.css("--bad"), markers: true, dash: true, points: pts.filter((p) => p.first_rps_violating_slo != null).map((p) => [xs(p), p.first_rps_violating_slo]) },
      ],
      xLabel: f.label, yLabel: "offered rps", height: 230, yMin: 0, xFmt: (v) => (f.int && !Number.isInteger(+v.toFixed(3)) ? "" : f.fmt(+v.toFixed(3))), empty: running ? "Waiting for the first value to finish…" : "No measured points yet",
    });
    // p95 curves
    const curves = pts.map((p, i) => ({ name: f.fmt(p.value), color: C.css(SERIES[i % SERIES.length]), markers: true, points: p.curve.filter((c) => c.checkout_p95_ms > 0).map((c) => [c.offered_rps, c.checkout_p95_ms]) }));
    C.legend($("#s-legend2"), [...curves.map((c) => ({ name: c.name, color: c.color })), { name: `SLO ${slo.p95_ms} ms`, color: C.css("--bad"), dash: true }]);
    C.lineChart($("#s-curves"), { series: curves, xLabel: "offered rps", yLabel: "checkout p95 ms (log)", logY: true, hLines: [{ y: slo.p95_ms, label: "SLO" }], height: 260, empty: "No measured curves yet" });
    // live
    const secs = (t && t.seconds) || [];
    const vals = [...new Set(secs.map((s) => s.value))];
    const live = vals.map((v, i) => ({ name: f.fmt(v), color: C.css(SERIES[i % SERIES.length]), points: secs.filter((s) => s.value === v && s.checkout_p95_ms > 0).map((s) => [s.t, s.checkout_p95_ms]) }));
    C.legend($("#s-legend3"), live.map((l) => ({ name: l.name, color: l.color })));
    C.lineChart($("#s-live"), { series: live, xLabel: "seconds", yLabel: "ms (log)", logY: true, hLines: [{ y: slo.p95_ms, label: "SLO" }], height: 200, empty: "Starts streaming when an experiment runs" });
    // table
    if (!t) return;
    if (t.status === "error") $("#s-msg").innerHTML = `<div class="notice bad small">${esc(t.error)}</div>`;
    if (!pts.length) { $("#s-table").innerHTML = running ? `<span class="muted">Running… resetting the testbed and sweeping ${esc(f.fmt(values[0]))} first.</span>` : `<span class="muted">No completed values.</span>`; return; }
    $("#s-table").innerHTML = `<div class="scroll-x"><table class="t"><tr><th>${esc(f.label)}</th><th>last rps OK</th><th>first rps ✗</th><th>tested</th><th>worst p95</th><th>vs first value</th><th>sweep</th></tr>
      ${pts.map((p, i) => `<tr><td><b>${esc(f.fmt(p.value))}</b>${i === 0 ? '<div class="tiny">baseline</div>' : ""}</td>
        <td>${p.last_rps_meeting_slo ?? "none"}</td><td>${p.first_rps_violating_slo ?? '<span class="tiny">not observed</span>'}</td>
        <td class="tiny">${p.tested_rps ? `${p.tested_rps[0]}–${p.tested_rps[1]} rps` : "–"}${p.client_saturated_steps.length ? `<br>⚠️ client saturated at ${p.client_saturated_steps.join(", ")}` : ""}${p.aborted ? `<br>${esc(p.aborted)}` : ""}</td>
        <td>${p.worst_p95_ms != null ? Math.round(p.worst_p95_ms) + " ms" : "–"}</td>
        <td class="small">${i === 0 ? "–" : esc(p.vs_first || (running ? "pending" : "–"))}</td><td><code>${esc(p.sweep_id)}</code></td></tr>`).join("")}</table></div>
      <div class="tiny" style="margin-top:8px">${t.status === "running" ? "Running." : `Status <b>${esc(t.status)}</b>. Testbed restored to its starting config${r.restore_error ? ` <b>failed: ${esc(r.restore_error)}</b>` : ""}.`}${r.saved_to ? ` Saved to <code>${esc(r.saved_to)}</code>.` : ""} “Not observed” means no SLO violation within the tested range, not that the constraint is gone.</div>`;
  }


  // ---- flash-sale shield
  const toggle = (id, label, on, hint) => `<label class="check"><input type="checkbox" id="${id}" ${on ? "checked" : ""}/> <span><b>${label}</b>${hint ? `<br><span class="tiny">${hint}</span>` : ""}</span></label>`;

  /** The same shield in front of the Flutterzon website (at its proxy, mirrored from this page). */
  async function renderShieldFz() {
    const el = $("#sh-fz"); if (!el) return;
    let f; try { f = await api("/api/flutterzon"); } catch (e) { el.innerHTML = `<h3>On the Flutterzon website</h3><div class="notice bad small">${esc(e.message)}</div>`; return; }
    const S = f.shield || {};
    if (!$("#sh-fz")) return;
    if (!S.available) { el.innerHTML = `<h3>On the Flutterzon website</h3><div class="notice bad small">Flutterzon proxy not reachable: no data (start everything with <code>make livelab-up</code>).</div>`; return; }
    const L = S.layers || {}, C = S.counters || {};
    const on = (b) => `<span class="fz-chip ${b ? "ok" : ""}">${b ? "on" : "off"}</span>`;
    const n = (k) => C[k] || 0;
    el.innerHTML = `<h3>On the Flutterzon website <span class="label-chip live">${S.guarding ? "guarding" : "inactive"}</span></h3>
      <div class="tiny" style="margin-bottom:8px">Same settings, enforced at the Flutterzon proxy (:8000) for the website's add-to-cart and checkout. ${f.mirroring ? "" : "<b>Mirroring is off</b>: the website runs without the shield."}</div>
      <div class="fz-groups">waiting room ${on(L.waiting_room)} drop mode ${on(L.force_queue)} bot defence ${on(L.bot_defense)} reservations <span class="fz-chip" title="${esc(S.reservations_note || "")}">not applied</span></div>
      <div class="kpis" style="margin-top:8px">${kpi(S.room_open ? "open" : "closed", "waiting room")}${kpi(S.queue_length ?? 0, "in queue")}${kpi(S.admitted_total ?? 0, "admitted")}${kpi(S.purchase_rps ?? 0, "purchase req/s")}</div>
      <div class="tiny" style="margin-top:8px">refused: ${n("queue_required")} sent to queue · ${n("challenged")} challenged · ${n("blocked")} blocked as bots · ${n("rate_limited_ip") + n("rate_limited_device")} rate-limited · ${n("pow_solved")} verifications solved${S.wait_p95_s != null ? ` · queue wait p95 ${S.wait_p95_s} s` : ""}</div>
      <div class="tiny">Reservations are not applied on Flutterzon: it has no stock-hold mechanism (its checkout reads and writes stock without a transaction).</div>
      ${S.sync && S.sync.error ? `<div class="notice bad small">${esc(S.sync.error)}</div>` : ""}`;
  }

  async function shieldTab() {
    const body = $("#lab-body");
    const st = await api("/api/lab/shield");
    const c = st.config;
    body.innerHTML = `
      <div class="lab-grid">
        <div class="stack">
          <div class="panel controls">
            <h3>Shield layers <span class="label-chip live">this store + Flutterzon</span></h3>
            <div class="tiny" style="margin-bottom:8px">Changes apply instantly to real shoppers (no restart), on this store and on the Flutterzon website (at its proxy, within a second). The shield guards add-to-cart and checkout; browsing stays open.</div>
            ${toggle("sh-waiting_room", "Virtual waiting room", c.waiting_room, "Queue new shoppers when traffic passes a threshold")}
            ${toggle("sh-force_queue", "Drop mode: always queue", c.force_queue, "Queue everyone, regardless of load")}
            ${toggle("sh-reservations", "Stock reservation with TTL", c.reservations, "Add-to-cart holds stock; unpaid holds expire")}
            ${toggle("sh-bot_defense", "Bot defence at the edge", c.bot_defense, "Rate limits, behaviour score, proof-of-work")}
            <h3 style="margin-top:12px">Waiting room</h3>
            ${slider("sh-admit_per_minute", "Admit shoppers / minute", 10, 3000, 10, c.admit_per_minute)}
            ${slider("sh-activate_rps", "Open when purchase rps ≥", 1, 400, 1, c.activate_rps)}
            ${slider("sh-max_active_shoppers", "…or active shoppers ≥", 5, 2000, 5, c.max_active_shoppers)}
            <h3 style="margin-top:12px">Reservations</h3>
            ${slider("sh-hold_ttl_s", "Hold TTL (s)", 5, 900, 5, c.hold_ttl_s)}
            ${slider("sh-max_per_customer", "Limited items: max per customer", 1, 10, 1, c.max_per_customer)}
            <h3 style="margin-top:12px">Bot defence</h3>
            ${slider("sh-ip_rate_per_s", "Per-IP rate (req/s)", 1, 50, 1, c.ip_rate_per_s)}
            ${slider("sh-device_rate_per_s", "Per-device rate (req/s)", 1, 50, 1, c.device_rate_per_s)}
            ${slider("sh-pow_bits", "Proof-of-work difficulty (bits)", 8, 20, 1, c.pow_bits)}
            ${slider("sh-challenge_score", "Challenge at score ≥", 0, 100, 5, c.challenge_score)}
            ${slider("sh-block_score", "Block at score ≥", 0, 100, 5, c.block_score)}
            <div style="display:flex;gap:8px"><button class="btn" id="sh-save" style="flex:1">Apply shield settings</button><button class="btn ghost" id="sh-reset" title="Clears queue, passes and counters">Clear state</button></div>
            <div id="sh-msg"></div>
          </div>
          <div class="panel controls">
            <h3>Drop test: shield off vs on</h3>
            <div class="tiny" style="margin-bottom:8px">Simulated shoppers and bots buy the limited turntable through the store's real API. Each arm resets its stock to a known baseline first.</div>
            ${slider("d-stock", "Units in the drop", 5, 200, 5, 50)}
            ${slider("d-humans", "Human shoppers", 20, 600, 10, 200)}
            ${slider("d-bots", "Bots", 0, 40, 1, 10)}
            ${slider("d-bot_rps", "Attempts / s per bot", 1, 30, 1, 8)}
            ${slider("d-arrival_s", "Humans arrive over (s)", 2, 30, 1, 10)}
            ${slider("d-abandon_pct", "Share who abandon their cart", 0, 0.8, 0.05, 0.25)}
            ${slider("d-hold_ttl_s", "Hold TTL during test (s)", 5, 120, 5, 20)}
            ${slider("d-patience_s", "Human patience in queue (s)", 10, 120, 5, 45)}
            <label class="check"><input type="checkbox" id="d-bots_solve_pow"/> Bots also solve proof-of-work</label>
            <div class="field"><label>Arms</label><select id="d-arms"><option value="both">Both: off, then on</option><option value="off">Shield off only</option><option value="on">Shield on only</option></select></div>
            <div style="display:flex;gap:8px"><button class="btn" id="d-run" style="flex:1">Run drop test</button><button class="btn danger" id="d-cancel" disabled>Stop</button></div>
          </div>
        </div>
        <div class="stack">
          <div class="panel" id="sh-fz"><h3>On the Flutterzon website</h3><div class="muted small">Loading…</div></div>
          <div class="kpis" id="sh-kpis"></div>
          <div class="panel"><h3>Shield right now</h3><div id="sh-legend"></div><div id="sh-chart"></div><div id="sh-counters" class="tiny"></div></div>
          <div class="panel"><h3>Drop test: stock over time</h3><div id="d-legend1"></div><div id="d-stock-chart"></div>
            <h3 style="margin-top:14px">Queue and human checkout latency</h3><div id="d-legend2"></div><div id="d-queue-chart"></div><div id="d-lat-chart"></div></div>
          <div class="panel"><h3>Drop test result</h3><div id="d-result" class="small muted">Run the drop test to compare the store with and without the shield.</div></div>
        </div>
      </div>`;
    bindSliders(body);
    const keys = ["admit_per_minute", "activate_rps", "max_active_shoppers", "hold_ttl_s", "max_per_customer", "ip_rate_per_s", "device_rate_per_s", "pow_bits", "challenge_score", "block_score"];
    $("#sh-save").addEventListener("click", async () => {
      const patch = Object.fromEntries(keys.map((k) => [k, +$("#sh-" + k).value]));
      ["waiting_room", "force_queue", "reservations", "bot_defense"].forEach((k) => (patch[k] = $("#sh-" + k).checked));
      try { renderShield(await api("/api/lab/shield/config", { method: "POST", body: JSON.stringify(patch) })); $("#sh-msg").innerHTML = `<div class="notice good small">Applied.</div>`; pollHealth(); }
      catch (err) { $("#sh-msg").innerHTML = `<div class="notice bad small">${esc(err.message)}</div>`; }
    });
    $("#sh-reset").addEventListener("click", async () => renderShield(await api("/api/lab/shield/reset", { method: "POST" })));
    $("#d-run").addEventListener("click", startDrop);
    $("#d-cancel").addEventListener("click", async () => { if (state.lab.drop) await api(`/api/lab/tests/${state.lab.drop.id}/cancel`, { method: "POST" }); });
    renderShield(st);
    renderShieldFz();
    state.lab.shieldPoll = setInterval(async () => {
      if (!$("#sh-kpis")) return clearInterval(state.lab.shieldPoll);
      try { renderShield(await api("/api/lab/shield")); } catch { /* ignore */ }
      renderShieldFz();
      if (state.lab.drop && state.lab.drop.status === "running") {
        state.lab.drop = await api(`/api/lab/tests/${state.lab.drop.id}`);
        renderDrop(state.lab.drop);
      }
    }, 1500);
    if (!state.lab.drop) {
      const last = (await api("/api/lab/history")).find((x) => x.kind === "drop");
      if (last) { try { state.lab.drop = await api(`/api/lab/tests/${last.id}`); } catch { /* server restarted */ } }
    }
    renderDrop(state.lab.drop || { seconds: [], status: "idle" });
  }

  function renderShield(st) {
    if (!$("#sh-kpis")) return;
    const c = st.counters || {};
    const layers = ["waiting_room", "reservations", "bot_defense"].filter((k) => st.config[k]).length;
    $("#sh-kpis").innerHTML = kpi(st.room_open ? "open" : "closed", `waiting room · ${layers}/3 layers on`, st.room_open ? "var(--s2)" : "") +
      kpi(st.queue_length, `in line (max ${st.max_queue})`) + kpi(st.active_shoppers, "active shoppers") + kpi(st.purchase_rps, "purchase-path rps (5 s)");
    const tl = st.timeline || [];
    const t0 = tl.length ? tl[0].ts : 0;
    const series = [
      { name: "in line", color: C.css("--s1"), points: tl.map((x) => [x.ts - t0, x.queue]) },
      { name: "active shoppers", color: C.css("--s3"), points: tl.map((x) => [x.ts - t0, x.active_shoppers]) },
      { name: "blocked + rate-limited / s", color: C.css("--s2"), points: tl.map((x) => [x.ts - t0, (x.blocked || 0) + (x.rate_limited_ip || 0) + (x.rate_limited_device || 0)]) },
    ];
    C.legend($("#sh-legend"), series.map((x) => ({ name: x.name, color: x.color })));
    C.lineChart($("#sh-chart"), { series, xLabel: "seconds (last 3 min)", yLabel: "count", height: 200, yMin: 0, empty: "No purchase-path traffic yet" });
    const show = ["requests", "queue_required", "joined_queue", "challenged", "pow_solved", "pow_failed", "blocked", "rate_limited_ip", "rate_limited_device"];
    $("#sh-counters").innerHTML = show.map((k) => `${k.replace(/_/g, " ")}: <b>${c[k] || 0}</b>`).join(" · ") +
      (st.wait_p95_s != null ? ` · queue wait p95: <b>${st.wait_p95_s}s</b>` : "") + ` · admitted: <b>${st.admitted_total}</b>`;
  }

  async function startDrop() {
    const ids = ["stock", "humans", "bots", "bot_rps", "arrival_s", "abandon_pct", "hold_ttl_s", "patience_s"];
    const params = Object.fromEntries(ids.map((k) => [k, +$("#d-" + k).value]));
    params.bots_solve_pow = $("#d-bots_solve_pow").checked;
    params.arms = $("#d-arms").value;
    try {
      state.lab.drop = await api("/api/lab/tests", { method: "POST", body: JSON.stringify({ kind: "drop", params }) });
      $("#d-result").innerHTML = `<span class="muted">Running… each arm takes roughly arrival + checkout time + the hold TTL.</span>`;
      renderDrop(state.lab.drop);
    } catch (err) { $("#d-result").innerHTML = `<div class="notice bad">${esc(err.message)}</div>`; }
  }

  function renderDrop(t) {
    if (!$("#d-run")) return;
    const running = t.status === "running";
    $("#d-run").disabled = running; $("#d-cancel").disabled = !running;
    const s = t.seconds || [];
    const arms = [...new Set(s.map((x) => x.arm))];
    const starts = arms.map((a) => ({ x: s.find((x) => x.arm === a).t, label: `shield ${a}` }));
    const span = s.length ? { xMin: s[0].t, xMax: s[s.length - 1].t } : {};
    const lines = (key, name, color) => arms.map((a) => ({ name: arms.length > 1 ? `${name} (${a})` : name, color, dash: a === "off", points: s.filter((x) => x.arm === a && x[key] != null).map((x) => [x.t, x[key]]) }));
    const stockSeries = [...lines("available", "available", C.css("--s1")), ...lines("held", "reserved", C.css("--s4")), ...lines("sold", "sold", C.css("--s3"))];
    C.legend($("#d-legend1"), [{ name: "available", color: C.css("--s1") }, { name: "reserved (held / checking out)", color: C.css("--s4") }, { name: "units sold", color: C.css("--s3") }, { name: "stock", color: C.css("--bad"), dash: true }, { name: "dashed segment = shield off", color: C.css("--ink-2"), dash: true }]);
    const stock = t.params && t.params.stock;
    C.lineChart($("#d-stock-chart"), { ...span, series: stockSeries, xLabel: "seconds", yLabel: "units", height: 240, yMin: 0, vLines: starts, hLines: stock ? [{ y: stock, label: "stock" }] : [], empty: "Run the drop test" });
    C.legend($("#d-legend2"), [{ name: "shoppers in line", color: C.css("--s2") }, { name: "human checkout p95 (ms)", color: C.css("--s1") }, { name: `SLO ${state.health ? state.health.slo.p95_ms : 500} ms`, color: C.css("--bad"), dash: true }]);
    C.lineChart($("#d-queue-chart"), { ...span, series: lines("queue", "in line", C.css("--s2")), xLabel: "seconds", yLabel: "in line", height: 170, yMin: 0, vLines: starts, empty: "" });
    C.lineChart($("#d-lat-chart"), { ...span, series: lines("checkout_p95_ms", "checkout p95", C.css("--s1")).map((x) => ({ ...x, points: x.points.filter((p) => p[1] > 0) })), xLabel: "seconds", yLabel: "ms", height: 170, yMin: 0, yUnit: " ms", vLines: starts, hLines: [{ y: state.health ? state.health.slo.p95_ms : 500, label: "SLO" }], empty: "" });
    if (running || t.status === "idle") return;
    if (t.status === "error") { $("#d-result").innerHTML = `<div class="notice bad">${esc(t.error)}</div>`; return; }
    const r = t.result || {};
    const A = r.arms || [];
    if (!A.length) { $("#d-result").innerHTML = `<span class="muted">Cancelled before an arm finished.</span>`; return; }
    const fmtObj = (o) => Object.entries(o || {}).map(([k, v]) => `${k.replace(/_/g, " ")} ${v}`).join(", ") || "–";
    const row = (label, f, good) => `<tr><td>${label}</td>${A.map((a) => { const v = f(a); const g = good && v != null ? good(a) : null; return `<td>${g === null ? "" : g ? "🟢 " : "🔴 "}<b>${v ?? "–"}</b></td>`; }).join("")}</tr>`;
    $("#d-result").innerHTML = `<div class="notice"><span class="label-chip live">${esc(LABEL())}</span> Drop of <b>${r.params.stock}</b> units, ${r.params.humans} humans, ${r.params.bots} bots at ${r.params.bot_rps}/s, ${Math.round(r.params.abandon_pct * 100)}% abandon, hold TTL ${r.params.hold_ttl_s}s. <span class="tiny">${esc(r.caveat)}</span></div>
      <div class="scroll-x"><table class="t"><tr><th>metric</th>${A.map((a) => `<th>shield ${a.arm}</th>`).join("")}</tr>
      ${row("units sold / stock", (a) => `${a.units_sold} / ${a.stock}`)}
      ${row("oversold units", (a) => a.oversold_units, (a) => a.oversold_units === 0)}
      ${row("units bought by bots", (a) => `${a.units_to_bots} (${a.bot_share_pct}%)`, (a) => a.bot_share_pct < 5)}
      ${row("units bought by humans", (a) => a.units_to_humans)}
      ${row("humans who tried and got one", (a) => a.human_success_pct + "%")}
      ${row("human checkout p95", (a) => a.human_checkout_p95_ms == null ? null : a.human_checkout_p95_ms + " ms", (a) => a.human_checkout_p95_ms != null && a.human_checkout_p95_ms <= (state.health ? state.health.slo.p95_ms : 500))}
      ${row("server errors (5xx / timeouts)", (a) => a.server_error_pct + "%", (a) => a.server_error_pct <= 1)}
      ${row("max queue · wait p50 / p95", (a) => `${a.max_queue} · ${a.queue_wait_p50_s ?? "–"}s / ${a.queue_wait_p95_s ?? "–"}s`)}
      ${row("expired holds returned to sale", (a) => a.expired_hold_units_returned + " units")}
      ${row("sold out after", (a) => a.sold_out_after_s == null ? "not sold out" : a.sold_out_after_s + " s")}
      ${row("human outcomes", (a) => fmtObj(a.humans))}
      ${row("bot attempts → outcomes", (a) => `${a.bot_attempts}: ${fmtObj(a.bot_outcomes)}`)}
      ${row("inventory at end (available / reserved)", (a) => `${a.inventory_available_end} / ${a.inventory_reserved_end}`)}
      </table></div>
      <div class="tiny" style="margin-top:6px">Oversold = units confirmed to buyers minus units in stock. A human who “tried” added to cart and didn't abandon.</div>`;
  }

  // ---- repository (real testbed runs only)
  const KNOB_SHORT = { checkout_workers: "checkout ×", inventory_workers: "inventory ×", payment_latency_ms: "pay ms", payment_failure_rate: "pay fail", order_delay_ms: "order ms", cache_enabled: "cache", db_pool_size: "pool" };
  const cfgText = (c, base) => Object.keys(KNOB_SHORT).filter((k) => k in c).map((k) => {
    const v = k === "cache_enabled" ? (c[k] ? "on" : "off") : c[k];
    const changed = base && c[k] !== base[k];
    return `<span class="${changed ? "chg" : ""}">${KNOB_SHORT[k]} ${v}</span>`;
  }).join(" · ");
  const pct = (v) => (v == null ? "–" : Math.round(v * 100) + "%");
  const verdictPill = (v) => `<span class="pill ${v.startsWith("consistent") ? "valid" : v.startsWith("contradicted") ? "violated" : v.startsWith("partially") ? "shifted" : ""}">${esc(v)}</span>`;
  const transferPill = (c) => `<span class="pill ${c.startsWith("unchanged") ? "valid" : c.startsWith("shifted") || c.startsWith("bound appeared") ? "shifted" : c.startsWith("violated") ? "violated" : ""}">${esc(c.split(":")[0].split(" (")[0])}</span>`;

  async function repoTab() {
    const body = $("#lab-body");
    const R = await api("/api/lab/repository");
    state.repo = R;
    const base = R.baseline_config, L = R.learned;
    const when = (ts) => (ts ? new Date(ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "–");
    body.innerHTML = `
      <div class="notice small"><span class="label-chip live">${esc(LABEL())}</span> Built only from real runs saved in <code>data/experiments</code>: ${R.sweeps} real sweep${R.sweeps === 1 ? "" : "s"} so far. Every Live-tests sweep and every What-if value adds to it. No queuing model is used. “Not observed” means no violation within the tested region, which is always shown.</div>
      <div class="panel">
        <h3>Measured constraints, one per testbed config</h3>
        <div class="tiny" style="margin-bottom:10px">Latest sweep per config; repeats are listed so you can see whether the bound is stable. Changed settings vs the baseline config are highlighted.</div>
        ${R.constraints.length ? `<div class="scroll-x"><table class="t"><tr><th>config</th><th>constraint (latest run)</th><th>status</th><th>tested</th><th>repeats</th><th>evidence</th></tr>
        ${R.constraints.map((c) => `<tr><td class="tiny">${c.is_baseline ? "<b>baseline</b><br>" : ""}${cfgText(c.config, base)}</td>
          <td><code>${esc(c.constraint)}</code></td>
          <td><span class="pill ${c.status === "observed" ? "valid" : c.status === "violated everywhere" ? "violated" : ""}">${esc(c.status)}</span></td>
          <td class="tiny">${c.tested_rps[0]}–${c.tested_rps[1]} rps${c.client_saturated_steps.length ? `<br>⚠️ client saturated at ${c.client_saturated_steps.join(", ")}` : ""}</td>
          <td class="tiny">${c.repeats}× ${c.repeats > 1 ? (c.stable ? "· stable" : `· <b>unstable</b>: ${c.repeat_intervals.map((i) => `(${i[0] ?? "–"}, ${i[1] ?? "–"}]`).join(" ")}`) : "· repeat to check stability"}</td>
          <td class="tiny">${c.evidence.slice(0, 3).map((e) => `<code>${esc(e.sweep_id)}</code> ${when(e.started_at)}`).join("<br>")}${c.evidence.length > 3 ? `<br>+${c.evidence.length - 3} more` : ""}</td></tr>`).join("")}</table></div>`
        : `<div class="empty">No real sweeps saved yet. Run a boundary sweep on <a href="#/live">Live tests</a> or an experiment on <a href="#/model">What-if</a>.</div>`}
      </div>
      <div class="panel">
        <h3>Transfer: how the constraint moves when one setting changes</h3>
        <div class="tiny" style="margin-bottom:10px">Paired: each value is compared with the first value of the <i>same</i> What-if experiment, measured minutes earlier, which controls for drift between runs. “Within noise” means the new bound lies inside the run-to-run spread seen when the first value's config was repeated.</div>
        ${R.transfer.length ? `<div class="scroll-x"><table class="t"><tr><th>setting</th><th>from → to</th><th>class</th><th>bound: from → to</th><th>held fixed</th><th>tested</th><th>experiment</th></tr>
        ${R.transfer.map((t) => `<tr><td><b>${esc(t.label)}</b></td><td>${esc(String(t.baseline_value))} → <b>${esc(String(t.value))}</b></td>
          <td>${transferPill(t.classification)}${t.within_noise ? '<div class="tiny"><b>within noise</b></div>' : ""}</td>
          <td class="small">${esc(t.classification.includes(":") ? t.classification.split(": ").slice(1).join(": ") : t.classification)}${t.baseline_spread ? `<div class="tiny">first value's last-OK spread over repeats: ${t.baseline_spread[0]}–${t.baseline_spread[1]} rps</div>` : '<div class="tiny">first value not repeated yet: noise unknown</div>'}</td>
          <td class="tiny">${t.base_is_default ? "baseline config" : cfgText(t.held_fixed, base)}</td>
          <td class="tiny">${t.tested_rps[0]}–${t.tested_rps[1]} rps${t.client_saturated_steps.length ? `<br>⚠️ client saturated at ${t.client_saturated_steps.join(", ")}` : ""}</td>
          <td class="tiny"><code>${esc(t.experiment)}</code><br>${when(t.started_at)}</td></tr>`).join("")}</table></div>`
        : `<div class="empty">No What-if experiments saved yet. Run one on <a href="#/model">What-if</a>.</div>`}
        <div class="tiny" style="margin-top:10px">${R.not_measurable.map((m) => `<b>${esc(m.mode)}</b>: not measured (${esc(m.why)})`).join(" · ")}.</div>
      </div>
      <div class="panel">
        <h3>Model-learned rules checked against real data</h3>
        <div class="tiny" style="margin-bottom:10px">Rules the discovery pipeline learned from the simulated dataset (<span class="label-chip model">verified in model</span>), evaluated on every real sweep step (<span class="label-chip live">validated on testbed</span>). A step counts as a violation when checkout p95 &gt; ${L.threshold_ms ?? 500} ms. Real steps: <b>${L.samples}</b> (${L.violations ?? 0} violations), ${L.excluded_saturated} client-saturated steps excluded.
          ${L.region && L.region.target_rps ? `Tested region: rps ${L.region.target_rps[0]}–${L.region.target_rps[1]}, checkout replicas ${L.region.checkout_replicas[0]}–${L.region.checkout_replicas[1]}, pool ${L.region.db_pool_size[0]}–${L.region.db_pool_size[1]}, cache ${L.region.cache_enabled[0] === L.region.cache_enabled[1] ? (L.region.cache_enabled[0] ? "on only" : "off only") : "off and on"}.` : ""}
          Verdict: consistent if precision and recall ≥ ${L.thresholds ? Math.round(L.thresholds.consistent * 100) : 80}%; contradicted if both &lt; 50%; needs ≥ ${L.thresholds ? L.thresholds.min_steps : 10} steps.</div>
        ${L.rules.length ? `<div class="scroll-x"><table class="t"><tr><th>ID</th><th>rule (⇒ p95 &gt; SLO)</th><th>model precision / recall</th><th>testbed precision / recall</th><th>fires on</th><th>verdict</th></tr>
        ${L.rules.map((r) => `<tr><td><b>${r.id}</b><div class="tiny">${esc(r.method)}</div></td><td><code>${esc(r.rule)}</code></td>
          <td class="tiny">${pct(r.model.precision)} / ${pct(r.model.recall)}</td>
          <td><b>${pct(r.testbed.precision)}</b> / <b>${pct(r.testbed.recall)}</b><div class="tiny">TP ${r.testbed.tp} · FP ${r.testbed.fp} · FN ${r.testbed.fn} · TN ${r.testbed.tn}</div></td>
          <td class="tiny">${r.testbed.fires} of ${r.testbed.n} steps</td><td>${verdictPill(r.verdict)}</td></tr>`).join("")}</table></div>` : `<div class="empty">No learned rules found.</div>`}
      </div>`;
  }


  // ------------------------------------------------------------------ inject (Flutterzon website playground)
  const INJ_GROUPS = [
    ["Request faults", "Slow down or break requests, per route or feature.", ["latency_ms", "latency_jitter_ms", "error_rate_pct", "error_type", "cpu_burn_ms", "payload_pad_kb"]],
    ["Dependencies", "Database and (simulated) payment gateway.", ["dependency_outage", "db_extra_latency_ms", "db_heavy_query_factor", "payment_latency_ms", "payment_decline_pct"]],
    ["Capacity & resilience", "Pools, cache, limits, timeouts, retries.", ["db_max_pool_size", "db_wait_queue_timeout_ms", "cache_enabled", "cache_ttl_s", "rate_limit_rps",
      "admission_concurrency", "admission_queue_size", "request_timeout_ms", "retry_count", "circuit_breaker_enabled"]],
    ["Infrastructure", "Backend processes and containers.", ["replicas", "backend_cpu_limit", "backend_memory_limit_mb"]],
  ];
  const INJ_LABEL = {
    latency_ms: "Added latency", latency_jitter_ms: "Latency jitter", error_rate_pct: "Error rate", error_type: "Error type",
    cpu_burn_ms: "CPU burn per request", payload_pad_kb: "Bigger responses", dependency_outage: "Dependency outage",
    db_extra_latency_ms: "Slow database", db_heavy_query_factor: "Heavy queries", payment_latency_ms: "Payment latency (simulated)",
    payment_decline_pct: "Payment declines (simulated)", db_max_pool_size: "DB pool size", db_wait_queue_timeout_ms: "DB pool wait timeout",
    cache_enabled: "Response cache", cache_ttl_s: "Cache TTL", rate_limit_rps: "Rate limit per client", admission_concurrency: "Max concurrent requests",
    admission_queue_size: "Admission queue", request_timeout_ms: "Request timeout", retry_count: "Proxy retries",
    circuit_breaker_enabled: "Circuit breaker", replicas: "Backend replicas", backend_cpu_limit: "CPU limit", backend_memory_limit_mb: "Memory limit",
  };
  const INJ_FEATURES = ["auth", "search", "products", "cart", "checkout", "orders", "admin"];
  const INJ_APPLY = { instant: "instant", reconnect: "reconnects DB", restart: "restarts backends", compose: "Docker only" };
  const INJ_DUR = [[30, "30 s"], [60, "1 min"], [120, "2 min"], [300, "5 min"], [600, "10 min"], [1800, "30 min"]];
  const INJ_PRESETS = [
    ["Slow checkout +300 ms", [["latency_ms", 300, "checkout", 120]]],
    ["Very slow checkout +1.5 s", [["latency_ms", 1500, "checkout", 120]]],
    ["Slow search +800 ms", [["latency_ms", 800, "search", 120]]],
    ["Whole site +400 ms", [["latency_ms", 400, "all", 120]]],
    ["Jittery site 200 ± 300 ms", [["latency_ms", 200, "all", 120], ["latency_jitter_ms", 300, "all", 120]]],
    ["Slow database +150 ms/query", [["db_extra_latency_ms", 150, "db", 120]]],
    ["Search errors 20 %", [["error_type", "503", "search", 120], ["error_rate_pct", 20, "search", 120]]],
    ["Checkout errors 10 %", [["error_type", "500", "checkout", 120], ["error_rate_pct", 10, "checkout", 120]]],
    ["CPU-bound handlers 80 ms", [["cpu_burn_ms", 80, "all", 120]]],
    ["Payment gateway down", [["dependency_outage", true, "payment", 120]]],
    ["Payment declines 30 %", [["payment_decline_pct", 30, "payment", 120]]],
    ["Big product pages +512 KB", [["payload_pad_kb", 512, "products", 120]]],
    ["Tiny DB pool (2)", [["db_max_pool_size", 2, "db", 300]]],
    ["Rate limit 5 req/s", [["rate_limit_rps", 5, "all", 300]]],
    ["Cache on", [["cache_enabled", true, "all", 0]]],
  ];
  const ij = { params: {}, safe: true, sig: "", events: [], fz: null, load: null, profiles: null };
  let injChaosBuf = "";
  function injChaosKey(e) {
    if (!$("#ij-chaos")) return;
    injChaosBuf = (injChaosBuf + (e.key || "")).slice(-5).toLowerCase();
    if (injChaosBuf === "chaos" && $("#ij-chaos").hidden) {
      $("#ij-chaos").hidden = false;
      $("#ij-chaos").scrollIntoView({ behavior: "smooth", block: "center" });
      injMsg("Chaos mode unlocked ☠", false);
    }
  }

  const injFmt = (p, v) => p.type === "bool" ? (v ? "on" : "off") : p.type === "enum" ? (v === "timeout" ? "timeout" : `HTTP ${v}`)
    : `${+(+v).toFixed(p.type === "float" ? 1 : 0)}${p.unit ? " " + p.unit : ""}`;
  const injLeft = (iso) => { if (!iso) return "until reset"; const s = Math.max(0, (Date.parse(iso) - Date.now()) / 1000); return s >= 60 ? `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")} left` : `${Math.ceil(s)} s left`; };

  async function injChaos(path, body, msg) {
    const el = $("#chaos-msg"); if (el) el.innerHTML = `<span class="muted">${esc(msg)}…</span>`;
    try {
      const r = await api(path, { method: "POST", body: JSON.stringify(body) });
      if (el) el.innerHTML = `<span style="color:var(--good)">${esc(msg)} ✓</span> <span class="muted">${esc(JSON.stringify(r).slice(0, 120))}</span>`;
      injLoadEvents();
      return r;
    } catch (e) { if (el) el.innerHTML = `<span style="color:var(--bad)">${esc(e.message)}</span>`; }
  }
  function injWireChaos() {
    const on = (id, fn) => { const b = $("#" + id); if (b) b.addEventListener("click", fn); };
    on("chaos-laggy", () => injChaos("/api/inject/set", { param: "latency_ms", value: 600, target: "all", duration_s: 120, reason: "chaos: make it laggy" }, "Lagging the whole site by 600 ms"));
    on("chaos-verylaggy", async () => {
      await injChaos("/api/inject/set", { param: "latency_ms", value: 2000, target: "all", duration_s: 120, reason: "chaos: make it crawl" }, "Latency 2 s");
      await injChaos("/api/inject/set", { param: "latency_jitter_ms", value: 1000, target: "all", duration_s: 120, reason: "chaos: make it crawl" }, "Adding jitter");
    });
    on("chaos-kill1", () => { if (confirm("Crash one Flutterzon backend process? It stays down until Recover.")) injChaos("/api/inject-chaos", { action: "kill_one" }, "Crashing 1 backend"); });
    on("chaos-killall", () => { if (confirm("Crash ALL backend processes? The website goes fully down until you Recover.")) injChaos("/api/inject-chaos", { action: "kill_all" }, "Crashing ALL backends"); });
    on("chaos-recover", () => injChaos("/api/inject-chaos", { action: "recover" }, "Restarting backends"));
    on("chaos-botnet", async () => {
      const max = (ij.profiles || { max_rps: 300 }).max_rps || 300;
      if (!confirm(`Unleash a simulated botnet of 40 bots flooding your LOCAL Flutterzon with repeated bursts up to ${max} req/s? (Auto-stops after ~2 min; never leaves this machine.)`)) return;
      const el = $("#chaos-msg"); if (el) el.innerHTML = `<span class="muted">Summoning the swarm…</span>`;
      try { await api("/api/inject/load/stop", { method: "POST", body: "{}" }); } catch { /* none running */ }
      try {
        // repeated_bursts: a constant flood at the ceiling PLUS waves of 150 bot journeys every 6 s,
        // checkout-heavy so it hammers the DB-writing purchase path hardest. Local only, ceiling enforced.
        await api("/api/inject/load/start", { method: "POST", body: JSON.stringify({ profile: "repeated_bursts", rps: max, burst_size: 150, burst_every_s: 6, checkout_share: 0.5, users: 40, duration_s: 120, reason: "botnet swarm (DDoS simulation)" }) });
        await api("/api/inject/set", { method: "POST", body: JSON.stringify({ param: "cpu_burn_ms", value: 10, target: "all", duration_s: 120, reason: "botnet swarm" }) });
        if (el) el.innerHTML = `<span style="color:var(--bad)">🤖 Botnet swarm unleashed — watch the chart turn red. Stop any time with the Load panel's Stop, or Recover.</span>`;
        injLoadLoad(); injLoadEvents();
      } catch (e) { if (el) el.innerHTML = `<span style="color:var(--bad)">${esc(e.message)}</span>`; }
    });
  }

  async function injectPage() {
    view.innerHTML = `
      <div class="lab-grid inj-grid">
        <div class="stack">
          <div class="panel controls">
            <h3>The website <span class="label-chip live">live</span></h3>
            <div class="tiny" style="margin-bottom:10px">Changes here hit the real Flutterzon website within a second. Faults switch themselves off when their timer runs out. Every change is logged below.</div>
            <a class="btn" style="width:100%" href="http://127.0.0.1:5173/" target="_blank" rel="noopener">Open Flutterzon website ↗</a>
            <div style="display:flex;gap:8px;margin-top:10px;align-items:center;justify-content:space-between">
              <label class="check" title="Blocks values above each knob's safe ceiling"><input type="checkbox" id="ij-safe" checked/> Safe mode</label>
              <button class="btn danger" id="ij-reset">Reset everything</button>
            </div>
            <div id="ij-msg"></div>
          </div>
          <div class="panel controls"><h3>Quick scenarios</h3>
            <div class="tiny" style="margin-bottom:8px">One click, 2 minutes, then it undoes itself.</div>
            <div class="inj-presets">${INJ_PRESETS.map(([l], i) => `<button class="inj-chip" data-preset="${i}">${esc(l)}</button>`).join("")}</div></div>
          <div class="panel controls" id="ij-load"><h3>Load on the website</h3><div class="muted small">Loading…</div></div>
          <div id="ij-knobs"><div class="panel muted small">Loading constraints…</div></div>
        </div>
        <div class="stack">
          <div class="panel" id="ij-active"></div>
          <div class="panel"><h3>Website response, live <span class="tiny">· real requests every 2 s · vertical lines = your changes</span></h3><div id="ij-legend"></div><div id="ij-chart"></div></div>
          <div class="panel" id="fz-card"><div class="muted small">Loading Flutterzon…</div></div>
          <div class="panel chaos" id="ij-chaos" hidden>
            <h3>☠ Chaos mode <span class="label-chip" style="background:color-mix(in srgb,var(--bad) 20%,var(--surface));color:var(--bad)">hidden</span></h3>
            <div class="tiny" style="margin-bottom:10px">Deliberately break the Flutterzon website to watch it fail and recover. <b>Local testbed only</b> — the swarm floods your own localhost server and physically cannot target any other host; every action is logged and auto-stops. Crashed backends stay down until you hit Recover.</div>
            <div class="inj-presets">
              <button class="inj-chip" id="chaos-laggy">Make it laggy (+600 ms)</button>
              <button class="inj-chip" id="chaos-verylaggy">Make it crawl (+2 s, jittery)</button>
              <button class="inj-chip chaos-red" id="chaos-kill1">💥 Crash 1 backend</button>
              <button class="inj-chip chaos-red" id="chaos-killall">☠ Crash ALL backends</button>
              <button class="inj-chip chaos-red" id="chaos-botnet">🤖 Botnet swarm (DDoS sim)</button>
              <button class="inj-chip chaos-green" id="chaos-recover">♻ Recover backends</button>
            </div>
            <div id="chaos-msg" class="tiny" style="margin-top:8px"></div>
          </div>
          <div class="panel"><h3>Event log</h3><ol class="inj-events" id="ij-events"></ol></div>
        </div>
      </div>`;
    $("#ij-safe").addEventListener("change", injSafe);
    $("#ij-reset").addEventListener("click", injReset);
    view.querySelector(".inj-presets").addEventListener("click", injPreset);
    window.removeEventListener("keydown", injChaosKey);
    window.addEventListener("keydown", injChaosKey);
    injWireChaos();
    await Promise.all([injLoadParams(), injLoadEvents(), injLoadLoad(), injLoadFz()]);
    renderFz();
    every(injLoadParams, 2000); every(injLoadEvents, 2500); every(injLoadLoad, 2000); every(injLoadFz, 2000); every(renderFz, 2000);
    every(injTick, 1000);
  }

  function injMsg(text, bad) {
    const el = $("#ij-msg"); if (!el) return;
    el.innerHTML = `<div class="notice ${bad ? "bad" : "good"}">${esc(text)}</div>`;
    clearTimeout(injMsg.t); injMsg.t = setTimeout(() => { if ($("#ij-msg")) $("#ij-msg").innerHTML = ""; }, bad ? 7000 : 3000);
  }

  async function injSet(param, value, target, duration_s, reason) {
    try {
      const p = ij.params[param];
      const d = p && p.kind === "fault" && !duration_s ? 120 : duration_s;
      await api("/api/inject/set", { method: "POST", body: JSON.stringify({ param, value, target, duration_s: d, reason: reason || "Inject page" }) });
      injMsg(`${INJ_LABEL[param] || param} → ${p ? injFmt(p, value) : value} on ${target}`);
      await Promise.all([injLoadParams(true), injLoadEvents()]);
      return true;
    } catch (e) { injMsg(e.message, true); return false; }
  }

  async function injPreset(e) {
    const b = e.target.closest("[data-preset]"); if (!b) return;
    const [label, steps] = INJ_PRESETS[+b.dataset.preset];
    b.disabled = true;
    for (const [param, value, target, dur] of steps) if (!(await injSet(param, value, target, dur, `scenario: ${label}`))) break;
    b.disabled = false;
  }

  async function injReset() {
    try { await api("/api/inject/reset", { method: "POST", body: "{}" }); injMsg("Everything is back to normal."); await Promise.all([injLoadParams(true), injLoadEvents()]); }
    catch (e) { injMsg(e.message, true); }
  }

  async function injSafe(e) {
    const on = e.target.checked;
    if (!on && !confirm("Turn safe mode off? Values up to each knob's hard maximum become allowed.")) { e.target.checked = true; return; }
    try { await api("/api/inject/safe-mode", { method: "POST", body: JSON.stringify({ enabled: on }) }); await injLoadParams(true); injLoadEvents(); }
    catch (err) { e.target.checked = !on; injMsg(err.message, true); }
  }

  async function injLoadParams(force) {
    let j;
    try { j = await api("/api/inject/params"); } catch (e) {
      if ($("#ij-knobs")) $("#ij-knobs").innerHTML = `<div class="panel"><div class="notice bad">Constraints unavailable: ${esc(e.message)}</div></div>`;
      return;
    }
    if (!$("#ij-knobs")) return;
    ij.safe = j.safe_mode; ij.params = Object.fromEntries(j.params.map((p) => [p.name, p]));
    $("#ij-safe").checked = ij.safe;
    const sig = JSON.stringify([ij.safe, j.params.map((p) => p.overrides.map((o) => [o.target, o.value, o.expires_at]))]);
    if (force || sig !== ij.sig) { ij.sig = sig; injRenderKnobs(); }
    injRenderActive();
  }

  function injTargets(p) {
    if (p.scope === "route") {
      const routes = p.targets.filter((t) => t.startsWith("/"));
      return `<option value="all">whole site</option><optgroup label="Feature">${INJ_FEATURES.map((f) => `<option value="${f}"${f === "checkout" ? " selected" : ""}>${f}</option>`).join("")}</optgroup>`
        + `<optgroup label="Single route">${routes.map((r) => `<option>${esc(r)}</option>`).join("")}</optgroup>`;
    }
    return p.targets.map((t) => `<option>${esc(t)}</option>`).join("");
  }

  function injKnob(p) {
    const isNum = p.type === "int" || p.type === "float";
    const hi = isNum ? (ij.safe && p.safe_max != null ? p.safe_max : p.max) : 0;
    const step = p.type === "float" ? (p.max <= 5 ? 0.1 : 1) : (p.max > 2000 ? 50 : p.max > 200 ? 10 : 1);
    let ctl;
    if (isNum) ctl = `<input type="range" class="ij-val" min="${p.min}" max="${hi}" step="${step}" value="${p.baseline}"/><input type="number" class="ij-num" min="${p.min}" max="${hi}" step="${step}" value="${p.baseline}"/><span class="tiny">${esc(p.unit)}</span>`;
    else if (p.type === "bool") ctl = `<label class="check"><input type="checkbox" class="ij-val"/> <span class="ij-bool">off</span></label>`;
    else ctl = `<div class="inj-seg">${p.choices.map((c) => `<button type="button" data-v="${c}" class="${c === String(p.baseline) ? "on" : ""}">${c}</button>`).join("")}</div><input type="hidden" class="ij-val" value="${p.baseline}"/>`;
    const tgt = p.scope === "route" || p.targets.length > 1 ? `<select class="ij-tgt" aria-label="where">${injTargets(p)}</select>` : `<input type="hidden" class="ij-tgt" value="${esc(p.targets[0])}"/>`;
    const dur = (p.kind === "fault" ? [] : [[0, "until reset"]]).concat(INJ_DUR).map(([v, l]) => `<option value="${v}"${v === (p.kind === "fault" ? 120 : 0) ? " selected" : ""}>${l}</option>`).join("");
    let warn = "";
    if (p.name === "dependency_outage") warn = `<div class="tiny">db: every database call fails, so pages show errors until you switch it off (the backends stay up). payment: checkout is refused.</div>`;
    if (p.name === "backend_cpu_limit") warn = `<div class="tiny">No Docker here, so the backends are throttled directly: they run for that share of every 100 ms and pause for the rest. Takes effect below 1 core. 4 = no limit.</div>`;
    if (p.name === "backend_memory_limit_mb") warn = `<div class="tiny">Caps each backend's JavaScript heap (restarts them, a few seconds of errors; data kept). Too small and Node runs out of memory. 4096 = no cap.</div>`;
    if (p.apply === "compose") warn = `<div class="tiny bad-t">Needs Docker Compose, which is not installed here, so it will be refused.</div>`;
    if (p.name === "replicas") warn = `<div class="tiny">Restarts the backends: a few seconds of errors. Data is kept.</div>`;
    const ov = p.overrides.length ? `<div class="inj-ovs">${p.overrides.map((o) => `<span class="inj-ov">${esc(o.target)}: <b>${esc(injFmt(p, o.value))}</b> · <span class="ij-left" data-exp="${esc(o.expires_at || "")}">${injLeft(o.expires_at)}</span><button type="button" data-clear="${esc(o.target)}" title="undo now">×</button></span>`).join("")}</div>` : "";
    return `<div class="inj-knob${p.overrides.length ? " on" : ""}" data-p="${p.name}">
      <div class="inj-head"><b>${esc(INJ_LABEL[p.name] || p.name)}</b><span class="inj-badge ${p.apply}">${INJ_APPLY[p.apply]}</span></div>
      <div class="tiny">${esc(p.description)}</div>${warn}
      <div class="inj-row">${ctl}</div>
      ${isNum ? `<div class="inj-scale"><span>${p.min}</span><span>${ij.safe && p.safe_max != null && p.safe_max < p.max ? `safe max ${p.safe_max} · hard ${p.max}` : `max ${p.max}`}</span></div>` : ""}
      <div class="inj-row">${tgt}<select class="ij-dur" aria-label="switch off after">${dur}</select><button class="btn ij-apply" type="button">Apply</button></div>${ov}</div>`;
  }

  function injRenderKnobs() {
    const host = $("#ij-knobs"); if (!host) return;
    const keep = {};
    host.querySelectorAll(".inj-knob").forEach((k) => { keep[k.dataset.p] = { t: k.querySelector(".ij-tgt").value, d: k.querySelector(".ij-dur").value, v: k.querySelector(".ij-val").value, c: k.querySelector(".ij-val").checked, dirty: k.dataset.dirty }; });
    host.innerHTML = INJ_GROUPS.map(([g, sub, names]) => `<div class="panel controls"><h3>${g}</h3><div class="tiny" style="margin-bottom:8px">${sub}</div>${names.filter((n) => ij.params[n]).map((n) => injKnob(ij.params[n])).join("")}</div>`).join("");
    host.querySelectorAll(".inj-knob").forEach((el) => injWire(el, keep[el.dataset.p]));
  }

  function injWire(el, prev) {
    const p = ij.params[el.dataset.p];
    const val = el.querySelector(".ij-val"), num = el.querySelector(".ij-num"), tgt = el.querySelector(".ij-tgt"), dur = el.querySelector(".ij-dur");
    const show = (v) => {
      if (p.type === "bool") { val.checked = !!v; el.querySelector(".ij-bool").textContent = v ? "on" : "off"; }
      else if (p.type === "enum") { val.value = v; el.querySelectorAll(".inj-seg button").forEach((b) => b.classList.toggle("on", b.dataset.v === String(v))); }
      else { val.value = v; num.value = v; }
    };
    const sync = () => { const o = p.overrides.find((x) => x.target === tgt.value); show(o ? o.value : p.baseline); };
    if (prev) { tgt.value = prev.t; dur.value = prev.d; }
    sync();
    if (prev && prev.dirty) { el.dataset.dirty = "1"; show(p.type === "bool" ? prev.c : prev.v); }
    const dirty = () => { el.dataset.dirty = "1"; };
    tgt.addEventListener("change", () => { delete el.dataset.dirty; sync(); });
    if (num) { val.addEventListener("input", () => { num.value = val.value; dirty(); }); num.addEventListener("input", () => { val.value = num.value; dirty(); }); }
    if (p.type === "bool") val.addEventListener("change", () => { el.querySelector(".ij-bool").textContent = val.checked ? "on" : "off"; dirty(); });
    el.querySelectorAll(".inj-seg button").forEach((b) => b.addEventListener("click", () => { val.value = b.dataset.v; el.querySelectorAll(".inj-seg button").forEach((x) => x.classList.toggle("on", x === b)); dirty(); }));
    el.querySelector(".ij-apply").addEventListener("click", async (e) => {
      e.target.disabled = true;
      const v = p.type === "bool" ? val.checked : p.type === "enum" ? val.value : Number(num.value);
      if (await injSet(p.name, v, tgt.value, Number(dur.value))) delete el.dataset.dirty;
      e.target.disabled = false;
    });
    el.querySelectorAll("[data-clear]").forEach((b) => b.addEventListener("click", () => injSet(p.name, p.baseline, b.dataset.clear, 0, "undone on Inject page")));
  }

  function injRenderActive() {
    const el = $("#ij-active"); if (!el) return;
    const act = Object.values(ij.params).flatMap((p) => p.overrides.map((o) => ({ p, o })));
    el.innerHTML = `<h3>Active injections ${act.length ? `<span class="label-chip live">${act.length}</span>` : ""}</h3>` + (act.length
      ? `<div class="inj-ovs">${act.map(({ p, o }) => `<span class="inj-ov big">${esc(INJ_LABEL[p.name] || p.name)} <b>${esc(injFmt(p, o.value))}</b> on ${esc(o.target)} · <span class="ij-left" data-exp="${esc(o.expires_at || "")}">${injLeft(o.expires_at)}</span></span>`).join("")}</div>`
      : `<div class="muted small">Nothing injected: the website runs normally. Pick a quick scenario or a knob on the left.</div>`);
  }

  function injTick() { document.querySelectorAll(".ij-left").forEach((s) => { s.textContent = injLeft(s.dataset.exp || null); }); }

  async function injLoadEvents() {
    try { ij.events = (await api("/api/inject/events?limit=150")).events.filter((e) => e.kind !== "auth_failure" && e.kind !== "load_auth_failure"); } catch { return; }
    const el = $("#ij-events"); if (!el) return;
    const lbl = (e) => {
      const p = ij.params[e.param];
      const f = (x) => (p ? injFmt(p, x) : typeof x === "object" && x ? "…" : String(x));
      if (e.kind === "reset") return "Reset everything";
      if (e.kind === "safe_mode") return `Safe mode ${e.new ? "on" : "off"}`;
      if (e.kind.startsWith("load_")) return `Load ${e.kind.slice(5)}${e.new && e.new.profile ? `: ${e.new.profile} at ${e.new.rps} req/s` : e.new && e.new.rps ? `: ${e.new.rps} req/s` : ""}`;
      return `${INJ_LABEL[e.param] || e.param} ${e.target || ""} ${e.kind === "revert" ? "back to" : "→"} ${f(e.new)}`;
    };
    el.innerHTML = ij.events.slice().reverse().slice(0, 60).map((e) => `<li><span class="t">${new Date(e.timestamp).toLocaleTimeString()}</span>
      <span class="k ${e.outcome !== "applied" ? "rej" : e.kind.startsWith("load") ? "load" : e.kind}">${e.outcome !== "applied" ? "refused" : esc(e.kind.replace("load_", "load "))}</span>
      <span>${esc(lbl(e))}${e.outcome !== "applied" && e.details && e.details.error ? ` <span class="tiny">(${esc(e.details.error)})</span>` : ""} <span class="tiny">· ${esc(e.actor)}${e.reason ? " · " + esc(e.reason) : ""}</span></span></li>`).join("") || `<li class="muted small">No changes yet.</li>`;
  }

  async function injLoadFz() {
    try { ij.fz = await api("/api/flutterzon"); } catch { ij.fz = null; }
    injChart();
  }

  function injChart() {
    const el = $("#ij-chart"); if (!el || !ij.fz) return;
    const now = Date.now() / 1000, slo = state.health ? state.health.slo.p95_ms : 500;
    const colors = ["--s1", "--s3", "--bad"].map((c) => C.css(c) || "#888");
    const series = ij.fz.routes.map((r, i) => ({ name: r.label, color: [C.css("--s1"), C.css("--good"), C.css("--warn")][i] || colors[i],
      points: (r.series || []).map((x) => [Math.round((x.t - now) * 10) / 10, x.ms]) }));
    const t0 = Math.min(-60, ...series.flatMap((s) => s.points.map((p) => p[0])));
    const vLines = ij.events.filter((e) => e.outcome === "applied" && ["set", "revert", "reset", "load_start", "load_stop", "load_change", "load_autostop"].includes(e.kind))
      .map((e) => ({ x: Math.round((Date.parse(e.timestamp) / 1000 - now) * 10) / 10, e })).filter((v) => v.x >= t0 && v.x <= 0)
      .map(({ x, e }) => ({ x, label: e.kind === "reset" ? "reset" : e.kind.startsWith("load") ? e.kind.replace("load_", "load ") : `${(INJ_LABEL[e.param] || e.param).split(" ")[0].toLowerCase()} ${e.kind === "revert" ? "off" : "on"}` }))
      .reduce((acc, v) => {   // changes within 1.5 s share one marker (reset + its reverts, multi-step scenarios)
        const last = acc[acc.length - 1];
        if (last && Math.abs(v.x - last.x) < 1.5) { if (!last.label.split(" + ").includes(v.label)) last.label += " + " + v.label; }
        else acc.push({ ...v });
        return acc;
      }, [])
      .map((v) => ({ ...v, label: v.label.length > 28 ? v.label.slice(0, 26) + "…" : v.label })).slice(-8);
    C.lineChart(el, { series, xLabel: "seconds ago", yLabel: "ms", hLines: [{ y: slo, label: `SLO ${slo} ms` }], vLines, xMax: 0, yMin: 0, height: 260, empty: "Waiting for the first probes (is Flutterzon running?)" });
    const lg = $("#ij-legend"); if (lg && !lg.dataset.done) { C.legend(lg, series.map((s) => ({ name: s.name, color: s.color }))); lg.dataset.done = "1"; }
  }

  async function injLoadLoad() {
    let j;
    try { j = await api("/api/inject-load"); } catch (e) {
      if ($("#ij-load")) $("#ij-load").innerHTML = `<h3>Load on the website</h3><div class="notice bad">${esc(e.message)}</div>`;
      return;
    }
    ij.load = j.snapshot; if (j.profiles) ij.profiles = j.profiles;
    const el = $("#ij-load"); if (!el) return;
    const s = ij.load, P = ij.profiles || { profiles: {}, max_rps: 300 };
    const running = s.state === "running";
    if (!el.dataset.built) {
      el.dataset.built = "1";
      const stressPeak = Math.min(P.max_rps, 240);
      el.innerHTML = `<h3>Load on the website</h3>
        <div class="tiny" style="margin-bottom:8px">Virtual shoppers using test accounts. Real users, products and orders are only read. Ceiling: ${P.max_rps} req/s.</div>
        <button class="btn" id="ijl-stress" style="width:100%;background:var(--bad);color:#fff;margin-bottom:6px">🔥 Flash-sale stress test</button>
        <div class="tiny" style="margin-bottom:10px">Hammers the site with a flash-sale spike up to ${stressPeak} req/s of simulated customers, plus CPU burn, so you watch the graph climb and go red. Auto-stops after ~90 s; turn on the shield first to see it hold the line.</div>
        <div class="field"><label>Pattern</label><select id="ijl-profile">${Object.entries(P.profiles).map(([k, v]) => `<option value="${k}" title="${esc(v.about)}"${k === "mixed" ? " selected" : ""}>${esc(v.label)}</option>`).join("")}</select></div>
        ${slider("ijl-rps", "Requests per second", 1, Math.min(200, P.max_rps), 1, 20)}
        ${slider("ijl-share", "Share of shoppers who check out", 0, 1, 0.05, 0.3)}
        <div class="field"><label>Run for</label><select id="ijl-dur"><option value="60">1 min</option><option value="120" selected>2 min</option><option value="300">5 min</option><option value="600">10 min</option></select></div>
        <div style="display:flex;gap:8px;margin-top:8px;flex-wrap:wrap"><button class="btn" id="ijl-start" style="flex:1">Start load</button><button class="btn secondary" id="ijl-burst">Burst 50</button><button class="btn danger" id="ijl-stop">Stop</button></div>
        <div id="ijl-status" class="inj-loadstatus"></div>`;
      bindSliders(el);
      const body = () => ({ profile: $("#ijl-profile").value, rps: +$("#ijl-rps").value, checkout_share: +$("#ijl-share").value, duration_s: +$("#ijl-dur").value, users: 40 });
      $("#ijl-start").addEventListener("click", async () => {
        try {
          if (ij.load && ij.load.state === "running") { const b = body(); await api("/api/inject/load/set", { method: "POST", body: JSON.stringify({ rps: b.rps, checkout_share: b.checkout_share }) }); injMsg("Load updated while running"); }
          else { await api("/api/inject/load/start", { method: "POST", body: JSON.stringify(body()) }); injMsg("Load started"); }
        } catch (e) { injMsg(e.message, true); }
        injLoadLoad(); injLoadEvents();
      });
      $("#ijl-stress").addEventListener("click", async () => {
        const peak = Math.min((ij.profiles || { max_rps: 300 }).max_rps, 240);
        const base = Math.max(1, Math.floor(peak / 4));
        try {
          // CPU burn makes it a real stress test (auto-reverts); then the flash-sale load spike.
          await api("/api/inject/set", { method: "POST", body: JSON.stringify({ param: "cpu_burn_ms", value: 15, target: "all", duration_s: 150, reason: "flash-sale stress test" }) });
          await api("/api/inject/load/start", { method: "POST", body: JSON.stringify({ profile: "flash_sale", rps: base, peak_multiplier: 4, pre_s: 10, spike_s: 45, duration_s: 90, checkout_share: 0.4, users: 40, reason: "flash-sale stress test" }) });
          injMsg(`Flash-sale stress test running: spiking to ~${base * 4} req/s`);
        } catch (e) { injMsg(e.message, true); }
        injLoadLoad(); injLoadEvents();
      });
      $("#ijl-burst").addEventListener("click", async () => { try { await api("/api/inject/load/burst", { method: "POST", body: JSON.stringify({ size: 50 }) }); } catch (e) { injMsg(e.message, true); } injLoadEvents(); });
      $("#ijl-stop").addEventListener("click", async () => { try { await api("/api/inject/load/stop", { method: "POST", body: "{}" }); } catch (e) { injMsg(e.message, true); } injLoadLoad(); injLoadEvents(); });
    }
    $("#ijl-start").textContent = running ? "Apply changes (live)" : "Start load";
    $("#ijl-burst").disabled = !running; $("#ijl-stop").disabled = !running;
    const g = s.generator || {}, n1 = (v) => v == null ? "–" : (+v).toFixed(1);
    $("#ijl-status").innerHTML = running
      ? `<b>${esc(s.profile)}</b> · ${esc(s.phase || "")} · ${Math.round(s.remaining_s || 0)} s left<br>requested <b>${n1(s.requested_rps)}</b> · achieved <b>${n1(s.achieved_rps)}</b> req/s · p95 ${s.p95_ms == null ? "–" : Math.round(s.p95_ms) + " ms"} · errors ${s.error_pct ?? "–"}%${g.saturated ? `<br><b class="bad-t">Load generator saturated: ${esc((g.reasons || []).join("; "))}</b>` : ""}`
      : `<span class="muted">Idle.</span>${s.last_stop ? ` <span class="tiny">Last run: ${esc(s.last_stop.reason)}</span>` : ""}`;
  }

  // ------------------------------------------------------------------ AI summary
  async function aiPage() {
    view.innerHTML = `
      <section class="card">
        <div class="card-head"><div><h2>AI diagnosis</h2><div class="muted small">Sends the current live metrics (SLO, per-route latency/errors, bottleneck heuristic, active faults, load, shield) to an LLM (Groq) and asks what is wrong. No secrets or personal data are sent; the API key stays on the server.</div></div></div>
        <div class="field" style="max-width:640px"><label>Question</label><input id="ai-q" value="What is the problem happening right now, and what should I change?"/></div>
        <div style="display:flex;gap:8px;margin:10px 0"><button class="btn" id="ai-run">🩺 Diagnose now</button><button class="btn secondary" id="ai-auto">Auto-refresh: off</button></div>
        <div id="ai-out"></div>
      </section>`;
    let auto = null;
    async function run() {
      const out = $("#ai-out"), btn = $("#ai-run");
      btn.disabled = true; out.innerHTML = `<div class="notice">Reading the live metrics and asking the model…</div>`;
      try {
        const r = await api("/api/ai-summary", { method: "POST", body: JSON.stringify({ question: $("#ai-q").value.slice(0, 400) }) });
        const paras = esc(r.summary).replace(/\n{2,}/g, "</p><p>").replace(/\n/g, "<br>");
        out.innerHTML = `<div class="ai-card"><div class="ai-body"><p>${paras}</p></div>
          <div class="tiny muted" style="margin-top:10px">model ${esc(r.model)}${r.tokens ? ` · ${r.tokens} tokens` : ""} · ${new Date(r.at * 1000).toLocaleTimeString()}</div>
          <details class="tiny" style="margin-top:8px"><summary>Data sent to the model</summary><pre class="ai-ctx">${esc(JSON.stringify(r.context, null, 2))}</pre></details></div>`;
      } catch (e) {
        const hint = (e.status === 503) ? " Set the key in .livelab/groq_token or $GROQ_API_KEY and restart the Lab." : "";
        out.innerHTML = `<div class="notice bad">${esc(e.message)}${hint}</div>`;
      } finally { btn.disabled = false; }
    }
    $("#ai-run").addEventListener("click", run);
    $("#ai-auto").addEventListener("click", (e) => {
      if (auto) { clearInterval(auto); auto = null; e.target.textContent = "Auto-refresh: off"; e.target.classList.remove("danger"); }
      else { auto = every(run, 30000); e.target.textContent = "Auto-refresh: 30 s"; e.target.classList.add("danger"); run(); }
    });
    run();
  }

  // ------------------------------------------------------------------ monitored sites
  const MONITOR = "http://127.0.0.1:8093";
  async function sitesPage() {
    let services = [];
    try { services = (await (await fetch(MONITOR + "/api/services")).json()).services || []; }
    catch { view.innerHTML = `<section class="card"><h2>Monitored websites</h2><div class="notice bad">Monitor is not reachable at ${esc(MONITOR)}. Start the stack with <code>make livelab-up</code>.</div></section>`; return; }
    const urlSite = (location.hash.split("?")[1] || "").match(/site=([^&]+)/);
    const saved = (urlSite && decodeURIComponent(urlSite[1])) || (() => { try { return localStorage.getItem("scopex_site") || services[0]?.id; } catch { return services[0]?.id; } })();
    view.innerHTML = `
      <section class="card">
        <div class="card-head"><div><h2>Monitored websites <span class="label-chip live">live</span></h2><div class="muted small">Measured server-side by Prometheus (every 5 s). SLO status, per-route and per-instance latency, DB and the bottleneck heuristic — the same view for each site.</div></div>
          <div class="head-actions"><a class="btn secondary" href="http://127.0.0.1:3001/d/scopex-sites" target="_blank" rel="noopener" title="Grafana (make grafana), login admin/admin">Open in Grafana ↗</a><div class="field" style="min-width:200px"><label>Site</label><select id="site-sel">${services.map((x) => `<option value="${esc(x.id)}"${x.id === saved ? " selected" : ""}>${esc(x.label)}</option>`).join("")}</select></div></div></div>
        <div id="site-kpis" class="kpis"></div>
        <div id="site-bn" class="tiny" style="margin:6px 0 2px"></div>
      </section>
      <div class="ov-grid">
        <section class="card"><div class="card-head"><h2>Routes</h2></div><div id="site-routes" class="scroll-x"></div></section>
        <section class="card"><div class="card-head"><h2>Instances</h2></div><div id="site-inst"></div></section>
      </div>`;
    $("#site-sel").addEventListener("change", (e) => { try { localStorage.setItem("scopex_site", e.target.value); } catch {} refreshSite(); });
    await refreshSite();
    every(refreshSite, 2500);
  }
  async function refreshSite() {
    const sel = $("#site-sel"); if (!sel) return;
    const svc = sel.value;
    let s;
    try { s = await (await fetch(`${MONITOR}/api/snapshot?service=${encodeURIComponent(svc)}`)).json(); }
    catch { if ($("#site-kpis")) $("#site-kpis").innerHTML = `<div class="notice bad">Monitor unreachable.</div>`; return; }
    if (!$("#site-kpis")) return;
    if (!s.prometheus || !s.prometheus.ok) {
      $("#site-kpis").innerHTML = `<div class="notice bad">No data: ${esc((s.overall && s.overall.reason) || "Prometheus unavailable")}.</div>`;
      $("#site-routes").innerHTML = ""; $("#site-inst").innerHTML = ""; $("#site-bn").innerHTML = ""; return;
    }
    const o = s.overall || {}, ms = (v) => v == null ? "–" : (v >= 1000 ? (v / 1000).toFixed(2) + " s" : Math.round(v) + " ms");
    const cls = { ok: "", warning: "warn", violated: "bad", idle: "", "no data": "" };
    const k = (v, lab, c) => `<div class="kpi"><div class="v"${c ? ` style="color:var(${c})"` : ""}>${v}</div><div class="k">${lab}</div></div>`;
    const stColor = o.status === "violated" ? "--bad" : o.status === "warning" ? "--warn" : o.status === "ok" ? "--good" : null;
    $("#site-kpis").innerHTML = k(esc(o.status || "–"), "SLO status", stColor) + k(ms(o.p95_ms), "overall p95", o.p95_ms > (s.slo?.p95_ms || 500) ? "--bad" : null)
      + k((o.rps ?? "–"), "req/s") + k((o.error_pct == null ? "–" : o.error_pct + "%"), "error rate", o.error_pct > (s.slo?.error_pct ?? 1) ? "--bad" : null)
      + k(`${o.instances_up ?? "–"}/${o.instances_total ?? "–"}`, "instances up", (o.instances_up < o.instances_total) ? "--bad" : null);
    const b = s.bottleneck || {};
    $("#site-bn").innerHTML = `<b>Likely bottleneck (heuristic, not proven):</b> ${b.suspect ? `<b>${esc(b.suspect.replace("_", " "))}</b> — ` : ""}${esc(b.explanation || "–")}`;
    const rs = (s.routes || []).filter((r) => r.rps || r.p95_ms != null).sort((a, c) => (c.rps || 0) - (a.rps || 0));
    $("#site-routes").innerHTML = rs.length ? `<table class="t"><tr><th>Route</th><th>req/s</th><th>p95</th><th>p99</th><th>err%</th><th>status</th></tr>
      ${rs.map((r) => `<tr><td><code>${esc(r.route)}</code></td><td>${r.rps ?? "–"}</td><td>${ms(r.p95_ms)}</td><td>${ms(r.p99_ms)}</td><td>${r.error_pct ?? "–"}</td><td><span class="fz-chip ${cls[r.status] || ""}">${esc(r.status)}</span></td></tr>`).join("")}</table>`
      : `<div class="empty">No traffic yet. Hit the site to see routes.</div>`;
    $("#site-inst").innerHTML = (s.instances || []).length ? `<table class="t"><tr><th>Instance</th><th>status</th><th>CPU</th><th>loop p99</th><th>DB pool</th><th>RSS</th></tr>
      ${s.instances.map((i) => `<tr><td>:${esc((i.instance || "").split(":").pop())}</td><td><span class="dot ${i.status === "ok" ? "ok" : "bad"}"></span>${esc(i.status)}</td>
        <td>${i.cpu_cores == null ? "–" : (i.cpu_cores * 100).toFixed(0) + "%"}</td><td>${ms(i.eventloop_lag_p99_ms)}</td>
        <td>${i.db_pool ? `${i.db_pool.active ?? "–"}/${i.db_pool.max ?? "–"}${i.db_pool.waiting ? ` +${i.db_pool.waiting} wait` : ""}` : "–"}</td><td>${i.rss_mb == null ? "–" : i.rss_mb + " MB"}</td></tr>`).join("")}</table>`
      : `<div class="empty">No instances.</div>`;
  }

  // ------------------------------------------------------------------ how it works (the maths)
  function mathPage() {
    const eq = (x) => `<div class="eq">${x}</div>`;
    const sec = (t, body) => `<section class="card math-sec"><h2>${t}</h2>${body}</section>`;
    const vpill = (v) => { const low = (v || "").toLowerCase();
      const c = low.includes("testbed") ? "ok" : low.includes("model") ? "warn" : low.includes("never") ? "muted" : "";
      return `<span class="fz-chip ${c}">${esc(v || "candidate")}</span>`; };
    view.innerHTML = `
      ${sec("The idea in one line", `
        <p class="math-lead">Find the <b>operational constraints</b> of a web system — the rules like “above 500 req/s with the cache off, the SLO breaks” — and <b>re-check them with far fewer experiments</b> after the infrastructure changes. The maths below is how a constraint goes from a guess to something <b>proven in a model</b> and then <b>validated on the real testbed</b>.</p>
        <div class="math-flow"><span>sample runs</span>→<span>learn a rule</span>→<span>Z3 tries to break it (CEGIS)</span>→<span>test the counterexample for real</span>→<span>refine</span>→<span class="math-flow-end">verified + validated</span></div>`)}

      ${sec("1 · SMT and Z3 — a solver that reasons about every configuration at once", `
        <p>An <b>SMT solver</b> (Satisfiability Modulo Theories) decides whether a logical formula can be true, over theories like real numbers and integers — not by trying values, but by proving it. We use <b>Z3</b>. The configuration space becomes variables with domains:</p>
        ${eq("target_rps ∈ [0, 800], checkout_replicas ∈ {1..8}, db_pool_size ∈ {2..100}, cache_enabled ∈ {0,1}")}
        <p>Given a candidate constraint <code>C</code> (what we believe is safe) and a model <code>V</code> of “SLO is violated”, we ask Z3 one question:</p>
        ${eq("∃ config.  C(config)  ∧  V(config)   — i.e. a config C allows but that still violates the SLO?")}
        <p><b>SAT</b> → Z3 returns such a config: a <b>counterexample</b>, proof that <code>C</code> is too loose. <b>UNSAT</b> → no such config exists; <code>C</code> is sound <i>within the model</i>.</p>`)}

      ${sec("2 · CEGIS — counterexample-guided refinement", `
        <p>A model can be wrong, so we never trust Z3 alone. <b>CEGIS</b> (Counterexample-Guided Inductive Synthesis) loops between the solver and the <i>real</i> testbed:</p>
        <ol class="math-steps">
          <li>Start from a candidate constraint <code>C</code>.</li>
          <li>Ask <b>Z3</b> for a counterexample: a config <code>C</code> allows but the SLO-violation model flags.</li>
          <li><b>UNSAT?</b> → no counterexample exists → <b>verified in the model</b>, stop.</li>
          <li><b>SAT?</b> → deploy that exact config on the <b>real microservices</b> and measure.</li>
          <li>If it really violates, add a clause excluding it: <code>C ← C ∧ clause</code>, and loop.</li>
        </ol>
        <p>The result is both a <b>symbolic proof</b> (Z3 finds no more counterexamples) and <b>empirical grounding</b> (every refinement came from a real measured violation).</p>
        <div style="margin:6px 0"><button class="btn secondary" id="math-cegis-run">Run CEGIS live (watch Z3 work)</button></div>
        <div id="math-cegis"><div class="muted small">Loading the real verification run…</div></div>`)}

      ${sec("3 · Learning the constraint from data", `
        <p>Before Z3 can check a rule, we have to <i>propose</i> one. From sampled runs — each a config labelled SLO-ok or SLO-violated — we learn a short, readable rule two ways:</p>
        <ul><li><b>Decision tree</b>: axis-aligned thresholds, e.g. <code>target_rps &gt; 487 and cache_enabled ≤ 0.5</code>.</li>
        <li><b>Sparse (L1 / Lasso) regression</b>: a weighted sum with most weights driven to zero, so only the few factors that matter remain.</li></ul>
        <p>Each rule is scored, and — the honest part — scored twice: on held-out samples (<b>in model</b>) and by re-measuring on the testbed (<b>on testbed</b>):</p>
        ${eq("precision = TP / (TP + FP),   recall = TP / (TP + FN),   support = fraction of runs the rule fires on")}
        <div id="math-learned"><div class="muted small">Loading the learned rules…</div></div>`)}

      ${sec("4 · Finding the boundary — stepping and bisection", `
        <p>For a fixed config, the <b>SLO bound</b> is the highest offered load that still meets the SLO. We step load up and bisect the gap between the last level that met the SLO and the first that broke it:</p>
        ${eq("bound ∈ (last_rps_meeting_slo,  first_rps_violating_slo]")}
        <p>These measured boundaries are the raw constraints the learner and Z3 then generalise. The ones measured on this testbed:</p>
        <div id="math-observed"><div class="muted small">Loading measured boundaries…</div></div>`)}

      ${sec("5 · Fewer experiments — Bayesian search", `
        <p>A full grid over F factors at L levels each costs:</p>
        ${eq("runs = L^F     e.g. 4^5 = 1024 experiments — and you'd repeat them after every infra change")}
        <p>Instead we fit a <b>Gaussian-process surrogate</b> of the boundary over the config space and choose the next config with an <b>acquisition function</b> — sampling where the model is most uncertain or most likely to move the boundary. Active sampling finds the same boundaries in a fraction of the runs. That reduction <i>is</i> the project's core claim: re-discovering constraints after an infrastructure change without re-running the whole grid.</p>`)}

      ${sec("The three honesty labels", `
        <div class="math-flow"><span class="fz-chip">candidate</span> → <span class="fz-chip warn">verified in model (Z3 UNSAT)</span> → <span class="fz-chip ok">validated on testbed</span></div>
        <p class="tiny muted" style="margin-top:8px">“Verified in model” is a proof under the model's assumptions — not a guarantee on real hardware. A rule is only trusted once a real run agrees. “Disappeared” always means “not observed in the tested region”, reported with the region and the closest point tested.</p>
        <p class="tiny muted">A fuller write-up with the queueing, retry, cache and recovery maths is on the <a href="#/live">Live tests</a> page → “Generate report”.</p>`)}
      `;
    loadMath(vpill);
    const rb = $("#math-cegis-run");
    if (rb) rb.addEventListener("click", async () => {
      rb.disabled = true; rb.textContent = "Z3 is working…";
      const host = $("#math-cegis"); if (host) host.innerHTML = `<div class="notice">Running the CEGIS loop live — Z3 proposing counterexamples, each tested on the model…</div>`;
      try { const c = await api("/api/lab/cegis/run", { method: "POST", body: JSON.stringify({ budget: 5 }) }); await renderCegisAnimated(c); }
      catch (e) { if ($("#math-cegis")) $("#math-cegis").innerHTML = `<div class="notice bad">${esc(e.message)}</div>`; }
      rb.disabled = false; rb.textContent = "Run CEGIS live (watch Z3 work)";
    });
  }
  async function renderCegisAnimated(c) {
    const host = $("#math-cegis"); if (!host) return;
    const H = c.history || [];
    host.innerHTML = `<div class="math-grid3">
      <div class="kpi"><div class="v" id="cg-it">0</div><div class="k">Z3 iterations</div></div>
      <div class="kpi"><div class="v" id="cg-re">0</div><div class="k">model checks</div></div>
      <div class="kpi"><div class="v" id="cg-vf" style="color:var(--warn)">…</div><div class="k">verified in model</div></div></div>
      <div class="math-constraint"><b>Started from:</b> <code>${esc(c.initial_constraint_str)}</code></div>
      <table class="t"><tr><th>#</th><th>Z3 result</th><th>Counterexample</th><th>Model check</th><th>Refinement</th></tr><tbody id="cg-rows"></tbody></table>
      <div id="cg-final"></div>`;
    for (let i = 0; i < H.length; i++) {
      await new Promise((r) => setTimeout(r, 900));
      const h = H[i];
      $("#cg-it").textContent = h.iteration;
      if (h.counterexample_config) $("#cg-re").textContent = (+$("#cg-re").textContent) + 1;
      const row = document.createElement("tr");
      row.innerHTML = `<td>${h.iteration}</td><td>${h.model_verification_status === "COUNTEREXAMPLE_FOUND" ? '<span class="fz-chip warn">counterexample (SAT)</span>' : '<span class="fz-chip ok">no counterexample (UNSAT)</span>'}</td>
        <td class="tiny">${h.counterexample_config ? esc(Object.entries(h.counterexample_config).map(([k, v]) => `${k}=${v}`).join(", ")) : "–"}</td>
        <td class="tiny">${h.real_metrics ? `p95 ${Math.round(h.real_metrics.p95_latency_ms)} ms · ${h.real_slo_violated ? '<b class="bad-t">violated ✓</b>' : "ok"}` : "–"}</td>
        <td class="tiny"><code>${esc(h.refinement_clause || "—")}</code></td>`;
      $("#cg-rows").appendChild(row);
    }
    await new Promise((r) => setTimeout(r, 500));
    const vf = $("#cg-vf"); if (vf) { vf.textContent = c.is_verified_in_model ? "yes" : "no"; vf.style.color = `var(${c.is_verified_in_model ? "--good" : "--warn"})`; }
    if ($("#cg-final")) $("#cg-final").innerHTML = `<div class="math-constraint ok" style="margin-top:8px"><b>Z3-verified constraint:</b> <code>${esc(c.final_constraint_str)}</code></div>`;
  }
  async function loadMath(vpill) {
    let d;
    try { d = await api("/api/lab/math"); } catch (e) {
      ["math-cegis", "math-learned", "math-observed"].forEach((id) => { if ($("#" + id)) $("#" + id).innerHTML = `<div class="notice bad">${esc(e.message)}</div>`; });
      return;
    }
    // CEGIS run
    const c = d.cegis;
    if ($("#math-cegis")) {
      if (!c || !c.history) $("#math-cegis").innerHTML = `<div class="muted small">No verification run on record yet.</div>`;
      else {
        const H = c.history;
        $("#math-cegis").innerHTML = `
          <div class="math-grid3">
            <div class="kpi"><div class="v">${c.iterations_run ?? H.length}</div><div class="k">Z3 iterations</div></div>
            <div class="kpi"><div class="v">${c.total_real_experiments ?? "–"}</div><div class="k">real testbed checks</div></div>
            <div class="kpi"><div class="v" style="color:var(${c.is_verified_in_model ? "--good" : "--warn"})">${c.is_verified_in_model ? "yes" : "no"}</div><div class="k">verified in model</div></div>
          </div>
          <div class="math-constraint"><b>Started from:</b> <code>${esc(c.initial_constraint_str)}</code></div>
          <div class="math-constraint ok"><b>Z3-verified after refinement:</b> <code>${esc(c.final_constraint_str)}</code></div>
          <table class="t" style="margin-top:10px"><tr><th>#</th><th>Z3 result</th><th>Counterexample Z3 proposed</th><th>Real testbed</th><th>Refinement added</th></tr>
          ${H.map((h) => `<tr><td>${h.iteration}</td>
            <td>${h.model_verification_status === "COUNTEREXAMPLE_FOUND" ? '<span class="fz-chip warn">counterexample (SAT)</span>' : '<span class="fz-chip ok">no counterexample (UNSAT)</span>'}</td>
            <td class="tiny">${h.counterexample_config ? esc(Object.entries(h.counterexample_config).map(([k, v]) => `${k}=${v}`).join(", ")) : "–"}</td>
            <td class="tiny">${h.real_metrics ? `p95 ${Math.round(h.real_metrics.p95_latency_ms)} ms · err ${h.real_metrics.error_rate_pct}% · ${h.real_slo_violated ? '<b class="bad-t">SLO violated ✓</b>' : "ok"}` : "–"}</td>
            <td class="tiny"><code>${esc(h.refinement_clause || "—")}</code></td></tr>`).join("")}</table>
          <p class="tiny muted" style="margin-top:6px">Each row: Z3 proposed a config its current rule wrongly allowed, that config was run for real, it genuinely broke the SLO, and the rule was tightened. When Z3 finally returns UNSAT, the constraint is verified in the model.</p>`;
      }
    }
    // Learned rules
    if ($("#math-learned")) {
      const L = d.learned || [];
      $("#math-learned").innerHTML = L.length ? `<table class="t"><tr><th>Rule</th><th>Method</th><th>In model (P / R)</th><th>On testbed (P / R)</th><th>Verdict</th></tr>
        ${L.map((r) => { const t = r.testbed || {}, mo = r.model || {};
          const pr = (o) => o && o.precision != null ? `${(o.precision * 100).toFixed(0)}% / ${(o.recall * 100).toFixed(0)}%` : (o && o.recall != null ? `– / ${(o.recall * 100).toFixed(0)}%` : "–");
          return `<tr><td><code>${esc(r.rule)}</code></td><td class="tiny">${esc((r.method || "").replace("_", " "))}</td><td>${pr(mo)}</td><td>${pr(t)}</td><td>${vpill(r.verdict)}</td></tr>`; }).join("")}</table>
        ${d.learned_region ? `<p class="tiny muted">Tested region: <code>${esc(JSON.stringify(d.learned_region))}</code></p>` : ""}` : `<div class="muted small">No learned rules on record.</div>`;
    }
    // Observed boundaries
    if ($("#math-observed")) {
      const O = d.observed_constraints || [];
      $("#math-observed").innerHTML = O.length ? `<table class="t"><tr><th>Config</th><th>Measured constraint</th><th>bound</th><th>stable?</th></tr>
        ${O.map((o) => { const cf = o.config || {};
          const cfg = `checkout×${cf.checkout_workers ?? "–"} · pay ${cf.payment_latency_ms ?? "–"}ms · cache ${cf.cache_enabled ? "on" : "off"} · pool ${cf.db_pool_size ?? "–"}`;
          return `<tr><td class="tiny">${esc(cfg)}</td><td><code>${esc(o.constraint)}</code></td><td class="tiny">(${o.last_rps_meeting_slo ?? "?"}, ${o.first_rps_violating_slo ?? "?"}]</td><td>${o.stable ? '<span class="fz-chip ok">stable</span>' : '<span class="fz-chip warn">varies</span>'}</td></tr>`; }).join("")}</table>` : `<div class="muted small">No measured boundaries yet — run a boundary sweep on Live tests.</div>`;
    }
  }

  // ------------------------------------------------------------------ guided demo (one-click story)
  let storyAbort = false;
  function storyPage() {
    const STEPS = [
      ["Reset to a clean baseline", "Clear any injected faults so the site starts healthy."],
      ["Baseline: the site is healthy", "Real requests to Flutterzon are fast and within the SLO."],
      ["Inject a fault: slow checkout +800 ms", "A constraint the operator did not know about."],
      ["The SLO breaks", "Checkout latency climbs past the 500 ms target - measured, live."],
      ["The monitor names the likely bottleneck", "A heuristic over Prometheus metrics (not proven cause)."],
      ["Learn the boundary with a sweep", "Step the load up and bisect where the SLO breaks."],
      ["Verify it with Z3 / CEGIS", "The solver refines the rule until no counterexample remains."],
      ["Recover", "Reset the fault; the site returns to baseline."],
    ];
    view.innerHTML = `
      <section class="card"><div class="card-head"><div><h2>One-click guided demo</h2><div class="muted small">Runs the whole SCOPE-X pipeline hands-off against the live site - about 2 minutes. Watch each step light up.</div></div>
        <div class="head-actions"><button class="btn" id="story-run">Run the guided demo</button><button class="btn danger" id="story-stop" disabled>Stop</button></div></div>
        <div class="story-live" id="story-live">checkout p95: <b>-</b></div>
        <ol class="story-steps" id="story-steps">${STEPS.map((x, i) => `<li id="story-${i}"><span class="story-dot"></span><div><b>${esc(x[0])}</b><div class="tiny muted">${esc(x[1])}</div><div class="tiny story-note" id="story-note-${i}"></div></div></li>`).join("")}</ol>
      </section>`;
    const setDot = (i, cls) => { const el = $("#story-" + i); if (el) el.className = cls; };
    const note = (i, html, bad) => { const el = $("#story-note-" + i); if (el) el.innerHTML = `<span class="${bad ? "bad-t" : ""}">${html}</span>`; };
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    async function fzProbe() { try { const f = await api("/api/flutterzon"); return (f.routes || []).find((r) => r.id === "checkout") || {}; } catch { return {}; } }
    let liveTimer = null;
    async function updateLive() { const c = await fzProbe(); const el = $("#story-live"); if (el) el.innerHTML = `checkout p95: <b class="${(c.p95_ms || 0) > 500 ? "bad-t" : ""}">${c.p95_ms == null ? "-" : Math.round(c.p95_ms) + " ms"}</b> ${esc(c.health || "")}`; }
    async function run() {
      storyAbort = false; $("#story-run").disabled = true; $("#story-stop").disabled = false;
      STEPS.forEach((_, i) => setDot(i, ""));
      liveTimer = setInterval(updateLive, 1500); updateLive();
      const step = async (i, fn) => { if (storyAbort) throw "abort"; setDot(i, "running"); await fn(); setDot(i, "done"); };
      try {
        await step(0, async () => { await api("/api/inject/reset", { method: "POST", body: "{}" }); await sleep(3000); });
        await step(1, async () => { await sleep(3000); const c = await fzProbe(); note(1, `healthy - checkout ${c.p95_ms == null ? "-" : Math.round(c.p95_ms) + " ms"}`); });
        await step(2, async () => { await api("/api/inject/set", { method: "POST", body: JSON.stringify({ param: "latency_ms", value: 800, target: "checkout", duration_s: 150, reason: "guided demo" }) }); note(2, "+800 ms applied to the checkout route"); await sleep(2000); });
        await step(3, async () => { for (let k = 0; k < 6; k++) { await sleep(1500); const c = await fzProbe(); if ((c.p95_ms || 0) > 500) { note(3, `SLO violated - checkout p95 ${Math.round(c.p95_ms)} ms > 500 ms`, true); return; } } note(3, "latency elevated"); });
        await step(4, async () => { try { const f = await api("/api/flutterzon"); const b = (f.monitor || {}).bottleneck || {}; note(4, b.explanation ? esc(b.explanation) : "no clear resource bottleneck - consistent with an injected delay"); } catch { note(4, "monitor unavailable"); } await sleep(1500); });
        await step(5, async () => {
          await api("/api/inject/reset", { method: "POST", body: "{}" }); await sleep(2500);
          note(5, "running a boundary sweep... (~40 s)");
          let t; try { t = await api("/api/lab/tests", { method: "POST", body: JSON.stringify({ kind: "sweep", params: { levels: [50, 100, 150, 200, 250], step_seconds: 4, checkout_share: 0.5 } }) }); }
          catch (e) { note(5, "sweep could not start: " + esc(e.message), true); return; }
          for (let k = 0; k < 40 && !storyAbort; k++) { await sleep(2000); const cur = await api(`/api/lab/tests/${t.id}`).catch(() => null); if (cur && cur.status !== "running") { const ob = (cur.result || {}).observed_bound; note(5, ob ? `learned: <code>${esc(ob.constraint)}</code>` : "sweep finished"); return; } }
          note(5, "sweep still running - moving on");
        });
        await step(6, async () => {
          note(6, "asking Z3 for counterexamples...");
          try { const v = await api("/api/lab/cegis/run", { method: "POST", body: JSON.stringify({ budget: 5 }) });
            note(6, `${v.is_verified_in_model ? "verified in model" : "not verified"} after ${v.iterations_run} Z3 iterations, ${v.total_real_experiments} testbed checks`); }
          catch (e) { note(6, "CEGIS failed: " + esc(e.message), true); }
          await sleep(1500);
        });
        await step(7, async () => { await api("/api/inject/reset", { method: "POST", body: "{}" }); await sleep(3000); const c = await fzProbe(); note(7, `recovered - checkout ${c.p95_ms == null ? "-" : Math.round(c.p95_ms) + " ms"}`); });
      } catch (e) { if (e !== "abort") console.error(e); }
      clearInterval(liveTimer); $("#story-run").disabled = false; $("#story-stop").disabled = true;
    }
    $("#story-run").addEventListener("click", run);
    $("#story-stop").addEventListener("click", () => { storyAbort = true; api("/api/inject/reset", { method: "POST", body: "{}" }).catch(() => {}); });
  }

  // ------------------------------------------------------------------ results & validity
  async function resultsPage() {
    view.innerHTML = `<section class="card">
      <div class="card-head"><div><h2>Results &amp; validity <span class="label-chip live">from disk</span></h2><div class="muted small">Every saved experiment run (data/experiments). Each row is reproducible: config, measured boundary, p95, whether the load generator saturated (a validity caveat), and the git commit.</div></div>
        <div class="head-actions"><select id="rf-kind"><option value="">All types</option></select><button class="btn" id="rf-csv">Download CSV</button></div></div>
      <div id="rf-summary" class="tiny muted" style="margin-bottom:8px"></div>
      <div id="rf-table" class="scroll-x"><div class="muted small">Loading runs…</div></div></section>
      <section class="card" id="rf-validity"><div class="card-head"><div><h2>Boundary confidence intervals <span class="label-chip live">repeats</span></h2>
        <div class="muted small">Every configuration that was measured more than once becomes a <b>distribution</b>, not a single number. For each, the capacity boundary (highest offered rps still meeting the SLO) is reported as mean ± sd with a 95% confidence interval (Student-t), and flagged <b>stable</b> or <b>noisy</b> from its run-to-run spread. A boundary without a CI is a guess; this is the science layer.</div></div></div>
        <div id="va-summary" class="tiny muted" style="margin-bottom:8px"></div>
        <div id="va-table" class="scroll-x"><div class="muted small">Loading repeats…</div></div></section>`;
    let runs = [];
    try { runs = (await api("/api/lab/runs?limit=500")).runs || []; }
    catch (e) { $("#rf-table").innerHTML = `<div class="notice bad">${esc(e.message)}</div>`; return; }
    const kinds = [...new Set(runs.map((r) => r.kind))].sort();
    $("#rf-kind").innerHTML = `<option value="">All types (${runs.length})</option>` + kinds.map((k) => `<option value="${esc(k)}">${esc(k)} (${runs.filter((r) => r.kind === k).length})</option>`).join("");
    const fmtCfg = (c) => `ck×${c.checkout_workers ?? "–"} · pay ${c.payment_latency_ms ?? "–"}ms · cache ${c.cache_enabled ? "on" : "off"} · pool ${c.db_pool_size ?? "–"}`;
    function render() {
      const f = $("#rf-kind").value;
      const rows = runs.filter((r) => !f || r.kind === f);
      const sat = rows.filter((r) => r.generator_saturated).length;
      $("#rf-summary").innerHTML = `${rows.length} runs · ${rows.filter((r) => r.valid).length} completed · <b class="${sat ? "bad-t" : ""}">${sat}</b> with load-generator saturation (treat their boundary as a lower bound)`;
      $("#rf-table").innerHTML = `<table class="t runs"><tr><th>Run</th><th>Type</th><th>Config</th><th>Measured constraint / boundary</th><th>p95@bound</th><th>Dur</th><th>Valid</th><th>Commit</th></tr>
        ${rows.map((r) => `<tr><td><code>${esc(r.id || "–")}</code></td><td><span class="kind">${esc(r.kind)}</span></td>
          <td class="tiny">${esc(fmtCfg(r.config || {}))}</td>
          <td class="small">${r.constraint ? `<code>${esc(r.constraint)}</code>` : r.bound_last_ok != null ? `bound (${r.bound_last_ok}, ${r.bound_first_violation}]` : "–"}</td>
          <td>${r.p95_at_bound_ms == null ? "–" : Math.round(r.p95_at_bound_ms) + " ms"}</td>
          <td class="tiny">${r.duration_s ?? "–"}s</td>
          <td>${r.generator_saturated ? '<span class="fz-chip warn" title="load generator saturated — boundary is a lower bound">caveat</span>' : r.valid ? '<span class="fz-chip ok">ok</span>' : '<span class="fz-chip">—</span>'}</td>
          <td class="tiny"><code>${esc(r.git_commit || "–")}</code></td></tr>`).join("")}</table>`;
    }
    $("#rf-kind").addEventListener("change", render);
    $("#rf-csv").addEventListener("click", () => {
      const cols = ["id", "kind", "status", "git_commit", "duration_s", "bound_last_ok", "bound_first_violation", "p95_at_bound_ms", "generator_saturated", "constraint"];
      const cfg = ["checkout_workers", "payment_latency_ms", "cache_enabled", "db_pool_size"];
      const esc2 = (v) => `"${String(v == null ? "" : v).replace(/"/g, '""')}"`;
      const head = [...cols, ...cfg.map((c) => "config_" + c)].join(",");
      const f = $("#rf-kind").value;
      const body = runs.filter((r) => !f || r.kind === f).map((r) => [...cols.map((c) => esc2(r[c])), ...cfg.map((c) => esc2((r.config || {})[c]))].join(",")).join("\n");
      const blob = new Blob([head + "\n" + body], { type: "text/csv" });
      const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "scopex_runs.csv"; a.click();
    });
    render();
    loadValidity();
  }

  // --- statistical validity layer (#3): CIs + stable/noisy per repeated boundary ---
  async function loadValidity() {
    let v;
    try { v = await api("/api/lab/validity"); }
    catch (e) { const t = $("#va-table"); if (t) t.innerHTML = `<div class="notice bad">${esc(e.message)}</div>`; return; }
    const s = v.summary || {};
    const ciBar = (r) => {
      if (!r.ci95_rps || r.repeats < 2) return `<span class="tiny muted">unreplicated</span>`;
      const lo = r.ci95_rps[0], hi = r.ci95_rps[1], span = Math.max(hi, 50);
      const L = (lo / span) * 100, W = Math.max(2, ((hi - lo) / span) * 100), M = (r.mean_rps / span) * 100;
      return `<div class="ci-bar" title="95% CI ${lo}–${hi} rps"><span class="ci-range" style="left:${L}%;width:${W}%"></span><span class="ci-mean" style="left:${M}%"></span></div>`;
    };
    const verdictChip = (r) => r.verdict === "stable" ? `<span class="fz-chip ok">stable</span>`
      : r.verdict === "noisy" ? `<span class="fz-chip warn">noisy</span>` : `<span class="fz-chip">1 run</span>`;
    $("#va-summary").innerHTML = `${s.configs} configs · <b>${s.replicated}</b> replicated (≥2 runs) · ${s.unreplicated} run once · `
      + `<b class="${s.noisy ? "bad-t" : ""}">${s.noisy}</b> noisy, ${s.stable} stable · median CV ${s.median_cv ?? "–"} · widest 95% CI ±${s.max_ci_halfwidth_rps ?? "–"} rps`;
    const reps = (v.rows || []).filter((r) => r.repeats >= 2);
    const singles = (v.rows || []).filter((r) => r.repeats < 2).length;
    $("#va-table").innerHTML = `<table class="t"><tr><th>Config</th><th>n</th><th>Boundary mean ± sd</th><th>95% CI (rps)</th><th>CV</th><th>Per-repeat samples</th><th>Verdict</th></tr>
      ${reps.map((r) => `<tr><td class="small">${r.is_baseline ? '<span class="fz-chip">baseline</span> ' : ""}${esc(r.label)}</td>
        <td>${r.repeats}</td>
        <td>${r.mean_rps ?? "–"}${r.sd_rps != null ? ` <span class="muted">± ${r.sd_rps}</span>` : ""} rps</td>
        <td><div class="ci-cell">${ciBar(r)}<span class="tiny">${r.ci95_rps ? `${r.ci95_rps[0]}–${r.ci95_rps[1]}` : "–"}</span></div></td>
        <td class="${r.cv != null && r.cv > v.stable_cv ? "bad-t" : ""}">${r.cv != null ? r.cv : "–"}</td>
        <td class="tiny muted">${(r.samples_rps || []).join(", ")}${r.right_censored ? ` <span title="never violated in range — under-counted">(${r.right_censored}↑)</span>` : ""}${r.left_censored ? ` <span title="violated at every level">(${r.left_censored}↓)</span>` : ""}</td>
        <td>${verdictChip(r)}<div class="tiny muted">${esc(r.reason)}</div></td></tr>`).join("")}
      ${reps.length ? "" : `<tr><td colspan="7" class="muted small">No configuration has been run more than once yet — run a sweep twice on the same config to get a confidence interval.</td></tr>`}
      ${singles ? `<tr><td colspan="7" class="tiny muted">+ ${singles} configuration(s) measured only once are not listed: no variance can be estimated from a single run.</td></tr>` : ""}</table>
      <p class="tiny muted">Boundary = ${esc(v.threshold_note)}. “Stable” means the coefficient of variation ≤ ${v.stable_cv} (or every repeat landed identically); “noisy” means it moves more than that run-to-run. ↑ = a repeat never violated the SLO in range (capacity under-counted); ↓ = a repeat violated at every level. Computed in <code>storefront/validity.py</code> from the real repeated runs.</p>`;
  }

  // ------------------------------------------------------------------ architecture & limitations
  function archPage() {
    const b = (x, y, w, t, sub, cls) => `<g class="arch-node ${cls || ""}"><rect x="${x}" y="${y}" width="${w}" height="46" rx="8"/><text x="${x + w / 2}" y="${y + 20}" text-anchor="middle" class="an-t">${t}</text><text x="${x + w / 2}" y="${y + 36}" text-anchor="middle" class="an-s">${sub}</text></g>`;
    const C = (c) => `var(${c})`;
    view.innerHTML = `
      <section class="card"><h2>How the pieces fit together</h2>
      <div class="arch-wrap"><svg viewBox="0 0 900 430" class="arch-svg" role="img" aria-label="Architecture diagram">
        <defs><marker id="ah" markerWidth="9" markerHeight="9" refX="7" refY="3" orient="auto"><path d="M0 0 L7 3 L0 6 z" fill="${C('--ink-3')}"/></marker></defs>
        ${b(20, 20, 150, "Website (browser)", ":5173 · React", "node-user")}
        ${b(20, 120, 150, "Automated shoppers", "visible + load gen", "node-user")}
        ${b(250, 70, 150, "SCOPE-X proxy", ":8000 · shield", "node-edge")}
        ${b(470, 20, 140, "Backends ×3", ":8105-8107 Node", "node-app")}
        ${b(470, 120, 140, "Myntra ×2", ":8205-8206", "node-app")}
        ${b(700, 70, 150, "MongoDB", ":27017", "node-db")}
        ${b(250, 180, 150, "Control plane", ":8090 knobs", "node-ctl")}
        ${b(250, 250, 150, "Load generator", ":8092 bots", "node-ctl")}
        ${b(470, 215, 140, "Prometheus", ":9091 scrape 5s", "node-obs")}
        ${b(700, 215, 150, "Monitor", ":8093 SLO/bottleneck", "node-obs")}
        ${b(470, 320, 380, "Constraint Lab (this dashboard)", ":8010 · Inject · Sweep · Z3/CEGIS · AI · Sites", "node-lab")}
        <g class="arch-edge" stroke="${C('--ink-3')}" fill="none" marker-end="url(#ah)">
          <path d="M170 50 H246"/><path d="M170 143 C210 143 215 100 246 95"/>
          <path d="M400 95 C430 95 440 50 466 45"/><path d="M400 110 C430 110 440 140 466 140"/>
          <path d="M610 45 C650 45 660 85 696 90"/><path d="M610 140 C650 140 665 100 696 95"/>
          <path d="M325 180 V130"/>
          <path d="M400 255 C430 255 440 60 466 55" stroke-dasharray="4 3"/>
          <path d="M540 166 V120" stroke-dasharray="3 3"/><path d="M540 166 V120"/>
          <path d="M610 240 H696"/><path d="M540 186 V166"/>
          <path d="M660 320 C640 300 700 270 775 261"/>
          <path d="M325 296 V226" stroke-dasharray="3 3"/>
        </g>
      </svg></div>
      <div class="arch-legend tiny">
        <span><i class="node-user"></i>user / traffic</span><span><i class="node-edge"></i>edge (proxy + shield)</span><span><i class="node-app"></i>app under test</span>
        <span><i class="node-db"></i>data</span><span><i class="node-ctl"></i>control / load</span><span><i class="node-obs"></i>observability</span><span><i class="node-lab"></i>lab</span>
      </div>
      <p class="tiny muted">Solid arrows = request path; dashed = metrics scrape / knob control. The control plane injects faults and the load generator drives traffic; Prometheus scrapes every backend; the monitor turns that into SLO status and a bottleneck heuristic.</p>
      </section>
      <section class="card"><h2>What this proves — and what it doesn't</h2>
      <table class="t"><tr><th>Claim</th><th>Evidence</th><th>Caveat</th></tr>
        ${[["Constraints are real, not assumed", "Measured by boundary sweeps on the running app", "Single machine; load generator shares the host"],
           ["Reusing old knowledge needs fewer experiments", "Only for some changes: see Relearn after change (many seeds, paired test). It helps for a slow payment API and hurts when the cache or replica count changes", "Simulated only; not shown on real infrastructure"],
           ["Verification is grounded", "Z3 (verified in model) + testbed re-check (validated)", "“Verified in model” is under model assumptions, not a hardware proof"],
           ["Generalises across apps", "Same hook monitors a 2nd site (Myntra); the same probe compares their limits", "Transfer measured only for a read-only product listing; see Cross-app transfer"],
           ["Faults are honest", "Real delay/CPU/DB faults; payment is simulated and labelled", "CPU limit is a process-level quota, not a cgroup"],
           ["Boundaries are statistically meaningful", "Results & validity page: every repeated config gets mean ± sd, a 95% CI (Student-t) and a stable/noisy verdict", "Few repeats so far, and every repeated configuration is currently noisy"]].map((r) => `<tr><td>${esc(r[0])}</td><td class="small">${esc(r[1])}</td><td class="tiny muted">${esc(r[2])}</td></tr>`).join("")}
      </table></section>`;
  }

  // ------------------------------------------------------------------ router
  const R = window.BZResearch({ api, esc, view, C, every });
  const SP = window.BZStrategies({ api, esc, view, C });
  const ROUTES = { "": ["overview", overviewPage], live: ["live", () => labPage(liveTab)], model: ["model", () => labPage(modelTab)], shield: ["shield", () => labPage(shieldTab)], repo: ["repo", () => labPage(repoTab)], inject: ["inject", injectPage], ai: ["ai", aiPage], sites: ["sites", sitesPage], math: ["math", mathPage], logs: ["logs", R.logsPage], formal: ["formal", R.formalPage], thesis: ["thesis", R.thesisPage], map: ["map", R.mapPage], advisor: ["advisor", R.advisorPage], predict: ["predict", R.predictPage], transfer: ["transfer", R.transferPage], story: ["story", storyPage], compare: ["compare", SP.comparePage], failures: ["failures", SP.failuresPage], experiments: ["experiments", SP.experimentsPage], policy: ["policy", SP.policyPage], results: ["results", resultsPage], arch: ["arch", archPage] };
  async function route() {
    const parts = (location.hash || "#/").slice(1).split("?")[0].split("/").filter(Boolean);
    const [page, render] = ROUTES[parts[0] || ""] || [null, null];
    state.page = page;
    setActive(page);
    clearInterval(state.lab.shieldPoll);
    state.timers.forEach(clearInterval); state.timers = [];
    window.scrollTo(0, 0);
    try {
      if (render) await render();
      else view.innerHTML = `<section class="card"><h2>Page not found</h2><a href="#/">Back to overview</a></section>`;
    } catch (err) {
      view.innerHTML = `<section class="card"><h2>Something went wrong</h2><div class="notice bad">${esc(err.message)}</div><p class="muted small">If the server just started, the testbed services may still be launching.</p></section>`;
    }
  }

  window.addEventListener("hashchange", route);
  initShell();
  route();
})();
