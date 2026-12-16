/* Strategy pages: before/after with Welch's t-test, failure visualisation, experiment tracker and
   the policy engine. Data comes from results/ and data/ on disk via storefront/strategies.py —
   nothing here is hard-coded. app.js passes in its helpers. */
window.BZStrategies = function ({ api, esc, view, C }) {
  const $ = (sel) => view.querySelector(sel);
  const bad = (sel, e) => { const el = $(sel); if (el) el.innerHTML = `<div class="notice bad">${esc(e.message)}</div>`; };
  const post = (path, body) => api(path, { method: "POST", body: JSON.stringify(body || {}) });
  const nice = (p) => (p === "all" ? "All profiles (mean)" : String(p).replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase()).replace(/\bApi\b/, "API"));
  const COLORS = { Fixed: "--s2", HPA: "--s1", QueueBacklog: "--s4", "SCOPE-X": "--accent" };
  const SIM = `<span class="label-chip model">simulated</span>`;

  const fmt = (metric, v) => {
    if (v == null) return "–";
    if (metric === "avg_p95_latency_ms") return `${v.toFixed(1)} ms`;
    if (metric === "hourly_cost_runrate") return `$${v.toFixed(3)}/hr`;
    return `${v.toFixed(metric === "avg_error_rate_pct" ? 2 : 1)}%`;
  };
  const pval = (p) => (p == null ? "–" : p < 0.0001 ? "< 0.0001" : p.toPrecision(2));
  /** Percent change, coloured: lower is better for every metric shown here. */
  const delta = (pct) => {
    if (pct == null) return "–";
    const cls = pct < 0 ? "good" : pct > 0 ? "bad" : "";
    return `<span class="st-delta ${cls}">${pct < 0 ? "↓" : pct > 0 ? "↑" : ""}${Math.abs(pct).toFixed(1)}%</span>`;
  };
  const sigChip = (s) => (s && s !== "ns" ? `<span class="st-sig">${esc(s)}</span>` : `<span class="st-sig ns">n.s.</span>`);

  // ------------------------------------------------------------ 1. before / after
  async function comparePage() {
    view.innerHTML = `<section class="card">
        <div class="card-head"><div><h2>Baselines vs SCOPE-X ${SIM}</h2>
          <div class="muted small" id="st-intro">Loading…</div></div>
          <div class="head-actions"><select id="st-profile" aria-label="Workload profile"></select></div></div>
        <div id="st-kpis" class="kpis"></div></section>
      <div id="st-pairs" class="st-pairs"></div>
      <section class="card"><div class="card-head"><div><h2>Statistical significance (Welch's two-tailed t-test)</h2>
        <div class="muted small">H₀: the baseline's mean equals SCOPE-X's mean. Mean difference = SCOPE-X − baseline, so negative is lower for SCOPE-X. *** p &lt; 0.001, ** p &lt; 0.01, * p &lt; 0.05.</div></div></div>
        <div id="st-sig" class="scroll-x"></div></section>`;
    const sel = $("#st-profile");
    async function load(profile) {
      let d;
      try { d = await api(`/api/lab/strategies?profile=${encodeURIComponent(profile)}`); } catch (e) { bad("#st-kpis", e); return; }
      if (!$("#st-kpis")) return;
      if (!d.available) { $("#st-kpis").innerHTML = `<div class="notice bad">${esc(d.reason)}</div>`; return; }
      if (!sel.options.length) sel.innerHTML = d.profiles.concat("all").map((p) => `<option value="${p}">${esc(nice(p))}</option>`).join("");
      sel.value = d.profile;
      const n = d.n_reps.join("/");
      $("#st-intro").innerHTML = `Each strategy run ${n}× per workload profile in the simulator, same traffic trace and seeds. SLO: p95 ≤ ${d.slo.p95_ms} ms and errors ≤ ${d.slo.error_pct}%. Both sides of every comparison use the <b>same</b> profile: <b>${esc(nice(d.profile))}</b>.`;
      const sx = d.stats["SCOPE-X"];
      $("#st-kpis").innerHTML = Object.keys(d.metrics).map((m) => `<div class="kpi"><div class="k">SCOPE-X · ${esc(d.metrics[m])}</div><div class="v">${fmt(m, sx[m].mean)}</div>
        ${sx[m].ci95 ? `<div class="tiny muted">95% CI ${fmt(m, sx[m].ci95[0])} – ${fmt(m, sx[m].ci95[1])}</div>` : ""}</div>`).join("");

      $("#st-pairs").innerHTML = d.pairs.map((p) => {
        const T = Object.fromEntries(p.tests.map((t) => [t.metric, t]));
        const lat = T.avg_p95_latency_ms, vio = T.slo_violation_pct, cost = T.hourly_cost_runrate;
        const costWord = cost.change_pct == null ? "" : cost.change_pct < 0 ? `${Math.abs(cost.change_pct).toFixed(1)}% cheaper` : cost.change_pct > 0 ? `${cost.change_pct.toFixed(1)}% more expensive` : "same cost";
        return `<section class="card st-pair">
          <div class="card-head"><h3><span class="st-dot" style="background:var(${COLORS[p.baseline]})"></span>${esc(p.label)} → SCOPE-X</h3>${d.profile === "all" ? "" : sigChip(lat.significance)}</div>
          <div class="st-ba">
            <div><div class="tiny muted">BEFORE</div><div class="st-big bad">${fmt(lat.metric, lat.before)}</div><div class="tiny muted">${fmt(vio.metric, vio.before)} violations</div></div>
            <div><div class="tiny muted">AFTER (SCOPE-X)</div><div class="st-big good">${fmt(lat.metric, lat.after)}</div><div class="tiny muted">${fmt(vio.metric, vio.after)} violations</div></div>
          </div>
          <table class="st-rows">
            <tr><td>p95 latency</td><td>${delta(lat.change_pct)}</td></tr>
            <tr><td>SLO violations</td><td>${delta(vio.change_pct)}</td></tr>
            <tr><td>Cost</td><td>${fmt(cost.metric, cost.after)} <span class="tiny ${cost.change_pct > 0 ? "st-warn" : "muted"}">(${esc(costWord)})</span></td></tr>
          </table></section>`;
      }).join("");

      $("#st-sig").innerHTML = d.profile === "all"
        ? `<div class="notice">t-tests are per profile. Pick a single profile to see them.</div>`
        : `<table class="t"><tr><th>Baseline</th><th>Metric</th><th>Baseline mean</th><th>SCOPE-X mean</th><th>Mean difference</th><th>t</th><th>p</th><th></th></tr>
          ${d.pairs.flatMap((p) => p.tests.map((t, i) => `<tr>${i === 0 ? `<td rowspan="${p.tests.length}"><b>${esc(p.label)}</b></td>` : ""}
            <td>${esc(t.label)}</td><td>${fmt(t.metric, t.before)}</td><td>${fmt(t.metric, t.after)}</td>
            <td>${t.mean_diff == null ? "–" : (t.mean_diff > 0 ? "+" : "") + (t.metric === "hourly_cost_runrate" ? t.mean_diff.toFixed(3) : t.mean_diff.toFixed(1))}</td>
            <td>${t.t_stat ?? "–"}</td><td>${pval(t.p_value)}</td><td>${sigChip(t.significance)}</td></tr>`)).join("")}</table>`;
    }
    sel.addEventListener("change", () => load(sel.value));
    await load("flash_sale");
  }

  // ------------------------------------------------------------ 2. failure visualisation
  async function failuresPage() {
    view.innerHTML = `<section class="card"><div class="card-head"><div><h2>Where each strategy fails ${SIM}</h2>
        <div class="muted small" id="fv-intro">Loading…</div></div>
        <div class="head-actions"><select id="fv-metric" aria-label="Metric"><option value="violation_pct">SLO violation %</option><option value="error_pct">Error rate %</option></select></div></div>
        <div id="fv-heat" class="scroll-x"></div></section>
      <div class="st-two">
        <section class="card"><div class="card-head"><div><h2>Recovery time</h2><div class="muted small">Seconds from the start of a violation until the SLO holds again, per run.</div></div></div><div id="fv-rec"></div></section>
        <section class="card"><div class="card-head"><div><h2>Time in violation</h2><div class="muted small">Seconds per run spent breaking the SLO.</div></div></div><div id="fv-dur"></div></section>
      </div>`;
    let d;
    try { d = await api("/api/lab/failures"); } catch (e) { bad("#fv-heat", e); return; }
    if (!$("#fv-heat")) return;
    if (!d.available) { $("#fv-heat").innerHTML = `<div class="notice bad">${esc(d.reason)}</div>`; return; }
    $("#fv-intro").textContent = `${d.runs} simulated runs: ${d.strategies.length} strategies × ${d.profiles.length} workload profiles. Darker = worse. Cell = mean over runs.`;
    function heat() {
      const key = $("#fv-metric").value, M = d[key];
      const max = Math.max(1, ...M.flat().filter((v) => v != null));
      $("#fv-heat").innerHTML = `<table class="t st-heat"><tr><th>Strategy</th>${d.profiles.map((p) => `<th>${esc(nice(p))}</th>`).join("")}</tr>
        ${d.strategies.map((s, i) => `<tr><td><span class="st-dot" style="background:var(${COLORS[s]})"></span><b>${esc(d.labels[s])}</b></td>
          ${M[i].map((v) => `<td><span class="st-cell" style="--a:${v == null ? 0 : Math.round(8 + (v / max) * 62)}%">${v == null ? "–" : v.toFixed(key === "error_pct" ? 2 : 1) + "%"}</span></td>`).join("")}</tr>`).join("")}</table>`;
    }
    function bars(sel, data) {
      const max = Math.max(1, ...Object.values(data).map((x) => x.max || 0));
      $(sel).innerHTML = d.strategies.map((s) => {
        const x = data[s];
        if (!x || !x.n) return `<div class="st-bar"><span>${esc(d.labels[s])}</span><div class="muted tiny">no runs</div></div>`;
        const L = (v) => (v / max) * 100;
        return `<div class="st-bar"><span>${esc(d.labels[s])}</span>
          <div class="st-track" title="min ${x.min}s · median ${x.median}s · max ${x.max}s">
            <i class="rng" style="left:${L(x.min)}%;width:${Math.max(0.6, L(x.max) - L(x.min))}%;background:var(${COLORS[s]})"></i>
            <i class="med" style="left:${L(x.median)}%"></i></div>
          <b>${x.mean}s</b></div>`;
      }).join("") + `<div class="tiny muted">Bar = min–max over ${Object.values(data)[0].n} runs, tick = median, number = mean.</div>`;
    }
    $("#fv-metric").addEventListener("change", heat);
    heat(); bars("#fv-rec", d.recovery_s); bars("#fv-dur", d.violation_s);
  }

  // ------------------------------------------------------------ 3. experiment tracker
  async function experimentsPage() {
    view.innerHTML = `<div id="ex-kpis" class="kpis"><div class="muted small">Loading…</div></div>
      <section class="card"><div class="card-head"><div><h2>Search efficiency ${SIM}</h2><div class="muted small" id="ex-search-intro"></div></div></div>
        <div id="ex-chart" class="chart"></div><div id="ex-search" class="scroll-x"></div></section>
      <section class="card"><div class="card-head"><div><h2>Recorded experiments</h2><div class="muted small" id="ex-rows-intro"></div></div>
        <div class="head-actions"><select id="ex-split" aria-label="Split"><option value="">All splits</option><option value="train">Train</option><option value="held_out">Held-out</option></select></div></div>
        <div id="ex-rows" class="scroll-x"></div></section>`;
    let d;
    try { d = await api("/api/lab/experiments"); } catch (e) { bad("#ex-kpis", e); return; }
    if (!$("#ex-kpis")) return;
    if (d.available) {
      $("#ex-kpis").innerHTML = [
        ["Experiments", d.total], ["Train / held-out", `${d.by_split.train || 0} / ${d.by_split.held_out || 0}`],
        [`p95 > ${d.threshold_ms} ms`, `${d.violating} (${Math.round((d.violating / d.total) * 100)}%)`], ["Workload profiles", Object.keys(d.by_profile).length],
      ].map(([k, v]) => `<div class="kpi"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`).join("");
    } else $("#ex-kpis").innerHTML = `<div class="notice bad">${esc(d.reason)}</div>`;

    const S = d.search;
    if (S) {
      const names = { bo: "Bayesian optimisation", random: "Random search", grid: "Grid search" };
      const col = { bo: "--accent", random: "--ink-3", grid: "--s2" };
      const tgt = Math.round(S.target_accuracy * 100);
      $("#ex-search-intro").textContent = `How many experiments each method needs before a model of ${S.target} predicts SLO violations (> ${S.threshold} ms) at ${tgt}% held-out accuracy. All start from the same ${S.n_init} initial experiments.`;
      C.lineChart($("#ex-chart"), {
        series: S.methods.map((m) => ({ name: names[m.id] || m.id, color: C.css(col[m.id] || "--s1"), points: m.curve.map(([x, y]) => [x, y * 100]) })),
        xLabel: "experiments run", yLabel: "held-out accuracy (%)", yMin: 0, yMax: 100, yUnit: "%", height: 300, hLines: [{ y: tgt, label: `target ${tgt}%` }],
      });
      $("#ex-search").innerHTML = `<table class="t"><tr><th>Method</th><th>Experiments to ${tgt}%</th><th>Final accuracy</th><th>Final R²</th><th>Final RMSE</th></tr>
        ${S.methods.map((m) => `<tr><td><span class="st-dot" style="background:var(${col[m.id] || "--s1"})"></span>${esc(names[m.id] || m.id)}</td>
          <td><b>${m.experiments_to_target ?? `not reached in ${S.n_init + S.n_steps}`}</b></td><td>${(m.final_accuracy * 100).toFixed(1)}%</td>
          <td>${m.final_r2 == null ? "–" : m.final_r2.toFixed(2)}</td><td>${m.final_rmse == null ? "–" : Math.round(m.final_rmse) + " ms"}</td></tr>`).join("")}</table>`;
    } else $("#ex-search").innerHTML = `<div class="empty">No search-efficiency study on record (data/active_learning_summary.json).</div>`;

    function rows() {
      if (!d.available) { $("#ex-rows").innerHTML = ""; return; }
      const f = $("#ex-split").value, R = d.rows.filter((r) => !f || r.split === f);
      $("#ex-rows-intro").textContent = `Most recent ${d.rows.length} of ${d.total}, from data/experiments.parquet. Red p95 = above ${d.threshold_ms} ms.`;
      $("#ex-rows").innerHTML = R.length ? `<table class="t"><tr><th>Experiment</th><th>Split</th><th>Profile</th><th>Target rps</th><th>Replicas</th><th>DB pool</th><th>Cache</th><th>Throughput</th><th>p95</th><th>Errors</th><th>Status</th></tr>
        ${R.map((r) => `<tr><td><code>${esc(r.experiment_id)}</code></td><td>${esc(r.split)}</td><td>${esc(nice(r.workload_profile))}</td><td>${r.target_rps}</td>
          <td>${r.checkout_replicas}</td><td>${r.db_pool_size}</td><td>${r.cache_enabled ? "on" : "off"}</td><td>${r.throughput_rps == null ? "–" : r.throughput_rps.toFixed(0)}</td>
          <td class="${r.p95_latency_ms > d.threshold_ms ? "st-warn" : ""}">${r.p95_latency_ms == null ? "–" : Math.round(r.p95_latency_ms) + " ms"}</td>
          <td>${r.error_rate_pct == null ? "–" : r.error_rate_pct.toFixed(1) + "%"}</td><td><span class="status ${r.status === "COMPLETED" ? "ok" : "bad"}">${esc(String(r.status).toLowerCase())}</span></td></tr>`).join("")}</table>`
        : `<div class="empty">No experiments in this split.</div>`;
    }
    $("#ex-split").addEventListener("change", rows);
    rows();
  }

  // ------------------------------------------------------------ 4. policy engine
  const POLICY_FIELDS = [
    ["workload_rps", "Workload (req/s)", 700], ["cpu_utilization_pct", "CPU utilisation (%)", 95], ["p95_latency_ms", "p95 latency (ms)", 620],
    ["error_rate_pct", "Error rate (%)", 2], ["current_replicas", "Checkout replicas", 2], ["current_db_pool_size", "DB pool per pod", 20],
    ["db_connection_limit", "Postgres connection limit", 200],
  ];
  function policyPage() {
    view.innerHTML = `<section class="card"><div class="card-head"><div><h2>Ask the decision engine ${SIM}</h2>
        <div class="muted small">Enter the cluster's current state. The engine proposes candidate actions, predicts each one's p95 and error rate with its Gaussian-process models, rejects any that break a validated constraint (SafetyGuard), and picks the best remaining one by utility (SLO vs cost). Predictions come from the model, not from the testbed.</div></div></div>
        <form id="pe-form" class="st-form">
          ${POLICY_FIELDS.map(([k, l, v]) => `<div class="field"><label for="pe-${k}">${esc(l)}</label><input id="pe-${k}" name="${k}" type="number" step="any" min="0" value="${v}" required/></div>`).join("")}
          <div class="field"><label for="pe-profile">Workload profile</label><select id="pe-profile" name="profile">${["flash_sale", "ramp", "viral_product", "slow_payment_api", "normal"].map((p) => `<option value="${p}">${esc(nice(p))}</option>`).join("")}</select></div>
          <div class="st-form-go"><button class="btn" type="submit" id="pe-go">Recommend</button></div>
        </form></section>
      <div id="pe-out"></div>`;
    $("#pe-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const body = Object.fromEntries(new FormData(ev.target).entries());
      $("#pe-go").disabled = true;
      $("#pe-out").innerHTML = `<section class="card"><div class="muted small">Evaluating… (the first request trains the GP models, which takes a few seconds)</div></section>`;
      let r;
      try { r = await post("/api/lab/policy", body); } catch (e) { bad("#pe-out", e); $("#pe-go").disabled = false; return; }
      $("#pe-go").disabled = false;
      if (!$("#pe-out")) return;
      const a = r.recommended_action || {}, cands = r.all_candidates || [];
      const ms = (v) => (v == null ? "–" : `${Math.round(v)} ms`);
      const safe = (s) => `<span class="status ${s === "safe" ? "ok" : s === "rejected" ? "bad" : ""}">${esc(s || "–")}</span>`;
      $("#pe-out").innerHTML = `<section class="card"><div class="card-head"><div><h2>Recommendation</h2><div class="muted small">${esc(a.description || "")}</div></div>${safe(a.safety_status)}</div>
          <div class="kpis">
            <div class="kpi"><div class="k">Action</div><div class="v">${esc(String(a.action_type || "–").replace(/_/g, " "))}</div></div>
            <div class="kpi"><div class="k">Predicted p95</div><div class="v">${ms(a.predicted_p95_ms)}</div><div class="tiny muted">± ${ms(a.predicted_p95_std)} (1 sd)</div></div>
            <div class="kpi"><div class="k">Predicted errors</div><div class="v">${a.predicted_error_rate_pct == null ? "–" : a.predicted_error_rate_pct.toFixed(2) + "%"}</div></div>
            <div class="kpi"><div class="k">Estimated cost</div><div class="v">${a.estimated_cost_hourly == null ? "–" : "$" + a.estimated_cost_hourly.toFixed(2) + "/hr"}</div></div>
          </div>
          <p class="tiny muted">Target config: ${a.target_replicas} replicas · DB pool ${a.target_db_pool_size} · CPU ${a.target_cpu_limit_milli}m · cache ${a.target_cache_enabled ? "on" : "off"} · admit ${Math.round((a.target_admission_rate ?? 1) * 100)}% of traffic.
          ${a.predicted_p95_std > (a.predicted_p95_ms || 0) ? " <b>The model is very uncertain here</b> (spread larger than the prediction): treat this as a hint and confirm it on the testbed." : ""}</p></section>
        <section class="card"><div class="card-head"><h2>All candidates considered</h2></div><div class="scroll-x"><table class="t">
          <tr><th>Action</th><th>Predicted p95</th><th>Errors</th><th>Cost</th><th>Utility</th><th>Safety</th><th>Why rejected</th></tr>
          ${cands.map((c) => `<tr${c.action_type === a.action_type && c.description === a.description ? ' class="st-chosen"' : ""}><td>${esc(c.description)}</td><td>${ms(c.predicted_p95_ms)}</td>
            <td>${c.predicted_error_rate_pct == null ? "–" : c.predicted_error_rate_pct.toFixed(2) + "%"}</td><td>${c.estimated_cost_hourly == null ? "–" : "$" + c.estimated_cost_hourly.toFixed(2)}</td>
            <td>${c.utility_score == null ? "–" : c.utility_score.toFixed(1)}</td><td>${safe(c.safety_status)}</td><td class="tiny">${esc(c.rejection_reason || "")}</td></tr>`).join("")}
        </table></div></section>`;
    });
    $("#pe-form").requestSubmit(); // show a worked example straight away; the user can change the inputs
  }

  return { comparePage, failuresPage, experimentsPage, policyPage };
};
