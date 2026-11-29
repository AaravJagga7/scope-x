/* Research pages: relearn-after-change study, live boundary map, capacity advisor,
   prediction vs reality, cross-app transfer. app.js passes in its helpers. */
window.BZResearch = function ({ api, esc, view, C, every }) {
  const $ = (sel) => view.querySelector(sel);
  const pct = (v) => (v == null ? "–" : `${Math.round(v * 1000) / 10}%`);
  const bad = (sel, e) => { const el = $(sel); if (el) el.innerHTML = `<div class="notice bad">${esc(e.message)}</div>`; };
  const post = (path, body) => api(path, { method: "POST", body: JSON.stringify(body || {}) });
  const METHOD = { random: ["Random, from scratch", "--ink-3"], scratch: ["Boundary-seeking, from scratch", "--s2"], reuse: ["Reuse old knowledge", "--accent"] };

  // ------------------------------------------------------------ 1. relearn after a change
  async function thesisPage() {
    view.innerHTML = `<section class="card">
      <div class="card-head"><div><h2>After a change, does old knowledge save experiments? <span class="label-chip model">simulated</span></h2>
        <div class="muted small" id="rl-intro"></div></div><div class="head-actions"><select id="rl-change" aria-label="Change"></select></div></div>
      <div id="rl-body"><div class="muted small">Loading study…</div></div></section>`;
    let d;
    try { d = await api("/api/lab/relearn"); } catch (e) { bad("#rl-body", e); return; }
    if (!$("#rl-body")) return;
    const tgt = Math.round(d.target_accuracy * 100);
    $("#rl-intro").innerHTML = `${d.seeds} random seeds per method, ${d.budget} new experiments each, scored on ${d.held_out} held-out points that are never queried. “Reuse” starts from a model fitted on ${d.n_old} experiments run <b>before</b> the change (already paid for, not counted). An exhaustive re-sweep would be ${d.full_grid} experiments. Every experiment here is a call to the <b>simulator</b>, not the real testbed.`;
    $("#rl-change").innerHTML = d.changes.map((c, i) => `<option value="${i}">${esc(c.title)}</option>`).join("");
    const need = (m) => (m.median_to_target == null ? `> ${d.budget}` : m.median_to_target);
    function verdict(c) {
      const p = c.paired;
      if (p.wilcoxon_p >= 0.05) return ["", "No clear difference"];
      return p.reuse_wins > p.scratch_wins ? ["ok", "Reuse helps"] : ["violated", "Reuse hurts"];
    }
    function render() {
      const c = d.changes[Number($("#rl-change").value)];
      $("#rl-body").innerHTML = `
        <div class="panel"><h3>Every change at a glance</h3><div class="scroll-x"><table class="t"><tr><th>Change</th><th>Old model, no new experiments</th><th>Median experiments to ${tgt}%: scratch</th><th>reuse</th><th>Seeds: reuse wins / ties / loses</th><th>p</th><th>Verdict</th></tr>
          ${d.changes.map((x) => { const [cls, text] = verdict(x); return `<tr${x.key === c.key ? ' class="hl"' : ""}><td>${esc(x.title)}</td><td>${pct(x.stale_accuracy)}</td>
            <td>${need(x.methods.scratch)} <span class="tiny muted">(${x.methods.scratch.reached}/${d.seeds} reached)</span></td>
            <td>${need(x.methods.reuse)} <span class="tiny muted">(${x.methods.reuse.reached}/${d.seeds} reached)</span></td>
            <td>${x.paired.reuse_wins} / ${x.paired.ties} / ${x.paired.scratch_wins}</td><td>${x.paired.wilcoxon_p < 0.001 ? "&lt;0.001" : x.paired.wilcoxon_p.toFixed(3)}</td>
            <td><span class="fz-chip ${cls}">${text}</span></td></tr>`; }).join("")}</table></div></div>
        <div class="panel"><h3>${esc(c.title)}: accuracy as experiments accumulate (mean and 95% interval)</h3><div id="rl-legend"></div><div id="rl-chart"></div>
          <div class="tiny muted">Thin lines are the 95% confidence interval of the mean over ${d.seeds} seeds. Balanced accuracy: 50% is a blind guess. The change flips the safe/violating label on ${c.boundary_moved_pct}% of held-out points.</div></div>
        <p class="tiny muted">p = paired Wilcoxon test over seeds on “experiments needed to reach and stay at ${tgt}%” (runs that never got there count as ${d.budget + 1}). One simulator, two knobs (traffic and DB pool) and a few changes: it does not show how reuse behaves on real infrastructure. Reproduce: <code>python scripts/run_relearn.py</code>, commit <code>${esc((d.git_commit || "").slice(0, 8))}</code> plus uncommitted work.</p>`;
      const series = [];
      Object.entries(METHOD).forEach(([key, [name, token]]) => {
        const m = c.methods[key], color = C.css(token);
        const line = (v) => v.map((y, i) => [i + 1, +(y * 100).toFixed(1)]);
        series.push({ name, color, points: line(m.mean) }, { name: `${name} (low)`, color: `color-mix(in srgb, ${color} 35%, transparent)`, points: line(m.lo), dash: true }, { name: `${name} (high)`, color: `color-mix(in srgb, ${color} 35%, transparent)`, points: line(m.hi), dash: true });
      });
      C.legend($("#rl-legend"), Object.values(METHOD).map(([name, token]) => ({ name, color: C.css(token) })));
      C.lineChart($("#rl-chart"), { series, xLabel: "new experiments after the change", yLabel: "balanced accuracy (%)", yMin: 40, yMax: 102, yUnit: "%", height: 340, hLines: [{ y: tgt, label: `${tgt}%` }] });
    }
    $("#rl-change").addEventListener("change", render);
    render();
  }

  // ------------------------------------------------------------ 2. live boundary map
  async function mapPage() {
    view.innerHTML = `<section class="card">
      <div class="card-head"><div><h2>Watch the boundary being relearned <span class="label-chip model">simulated</span></h2>
        <div class="muted small">Traffic (across) × DB connection pool (up). Green: confidently safe. Red: confidently violating. Grey: unknown. Each dot is one experiment, placed where the learner chose to look.</div></div>
        <div class="head-actions"><select id="mp-change" aria-label="Change"><option value="slow_payment">Payment API becomes slow</option><option value="cache_off">Cache switched off</option><option value="fewer_replicas">Replicas 10 → 6</option><option value="bigger_cpu">CPU limit 0.5 → 1 core</option></select>
          <label class="tiny">seed <input id="mp-seed" type="number" min="0" max="999" value="0" class="num"></label>
          <button class="btn" id="mp-play">Apply change and relearn</button></div></div>
      <label class="tiny"><input type="checkbox" id="mp-truth" checked> outline the true boundary after (solid) and before (dashed) the change</label>
      <div id="mp-body" class="map-grid"></div><div id="mp-note" class="tiny muted"></div></section>`;
    let run = 0, data = null, frame = 0;
    function outline(truth, d, cw, ch) {
      let path = "";
      for (let j = 0; j < d.ny; j++) for (let i = 0; i < d.nx; i++) {
        const k = j * d.nx + i, y = (d.ny - 1 - j) * ch;
        if (i + 1 < d.nx && truth[k] !== truth[k + 1]) path += `M${(i + 1) * cw} ${y}v${ch}`;
        if (j + 1 < d.ny && truth[k] !== truth[k + d.nx]) path += `M${i * cw} ${y}h${cw}`;
      }
      return path;
    }
    function draw() {
      const body = $("#mp-body"); if (!body || !data) return;
      const d = data, cw = 10, ch = 10, W = d.nx * cw, H = d.ny * ch;
      const X = (r) => ((r - d.rps_range[0]) / (d.rps_range[1] - d.rps_range[0])) * (W - cw) + cw / 2;
      const Y = (p) => H - (((p - d.pool_range[0]) / (d.pool_range[1] - d.pool_range[0])) * (H - ch) + ch / 2);
      const show = $("#mp-truth").checked;
      body.innerHTML = ["scratch", "reuse"].map((key) => {
        const frames = d.tracks[key], f = frames[frame];
        const cells = [...f.cells].map((s, k) => `<rect x="${(k % d.nx) * cw}" y="${(d.ny - 1 - Math.floor(k / d.nx)) * ch}" width="${cw}" height="${ch}" class="c-${s}"/>`).join("");
        const dots = frames.slice(1, frame + 1).map((x, i) => `<circle cx="${X(x.point.rps)}" cy="${Y(x.point.pool)}" r="${i === frame - 1 ? 6 : 3.5}" class="${x.point.violated ? "bad" : "good"}"/>`).join("");
        return `<div class="panel"><h3>${METHOD[key][0]}</h3><div class="tiny">${frame} experiments · accuracy <b>${pct(f.accuracy)}</b> · unknown ${f.unknown_pct}% of map</div>
          <svg viewBox="0 0 ${W} ${H}" class="bmap" role="img" aria-label="${METHOD[key][0]} boundary map">${cells}${show ? `<path d="${outline(d.truth_before, d, cw, ch)}" class="before"/><path d="${outline(d.truth_after, d, cw, ch)}" class="after"/>` : ""}${dots}</svg>
          <div class="tiny muted map-axis"><span>${d.rps_range[0]} rps</span><span>traffic → (pool ${d.pool_range[0]} bottom, ${d.pool_range[1]} top)</span><span>${d.rps_range[1]} rps</span></div></div>`;
      }).join("");
    }
    async function play() {
      const mine = ++run, btn = $("#mp-play");
      btn.disabled = true; btn.textContent = "Computing…";
      try { data = await api(`/api/lab/relearn/map?change=${$("#mp-change").value}&seed=${Number($("#mp-seed").value) || 0}`); }
      catch (e) { bad("#mp-body", e); return; }
      finally { btn.disabled = false; btn.textContent = "Apply change and relearn"; }
      if (!$("#mp-body") || mine !== run) return;
      frame = 0; draw();
      $("#mp-note").textContent = `${data.title}, seed ${data.seed}. This is a single seed, so either side can win; the “Relearn after change” page has the result over many seeds.`;
      const id = every(() => { if (mine !== run || frame >= data.tracks.reuse.length - 1) return clearInterval(id); frame++; draw(); }, 550);
    }
    $("#mp-play").addEventListener("click", play);
    $("#mp-truth").addEventListener("change", draw);
    play();
  }

  // ------------------------------------------------------------ 3. capacity advisor
  const cfgText = (c) => `checkout ×${c.checkout_workers} · inventory ×${c.inventory_workers} · pool ${c.db_pool_size} · cache ${c.cache_enabled ? "on" : "off"} · payment ${c.payment_latency_ms} ms · order ${c.order_delay_ms} ms`;
  async function runSteady(rps, say) {
    const t = await post("/api/lab/tests", { kind: "steady", params: { rps, duration: 15 } });
    for (let i = 0; i < 80; i++) {
      await new Promise((r) => setTimeout(r, 1000));
      const now = await api(`/api/lab/tests/${t.id}`);
      if (now.status !== "running" && now.status !== "pending") return now;
      say(`Testing ${rps} rps on the real testbed… ${i + 1}s`);
    }
    throw new Error("Test did not finish in time.");
  }
  const stepOf = (t) => {
    if (t.status !== "done" || !t.steps || !t.steps.length) throw new Error(`Test ended as “${t.status}” ${t.error || ""}`);
    return { ...t.steps[0], meets_slo: Boolean(t.result && t.result.meets_slo) };
  };
  function advisorPage() {
    view.innerHTML = `<section class="card"><h2>How much capacity do I need?</h2>
      <p class="muted small">Enter the traffic you expect. The advisor picks the cheapest configuration that was <b>actually measured</b> to cope with it (using its worst repeat), asks Z3 whether any learned rule fires, then can apply it and load-test it for real.</p>
      <div class="inline-form"><label class="field"><label for="ad-rps">Expected requests per second</label><input id="ad-rps" type="number" min="1" max="800" value="100"></label><button class="btn" id="ad-go">Recommend</button></div>
      <div id="ad-out"></div></section>`;
    $("#ad-go").addEventListener("click", async () => {
      const rps = Number($("#ad-rps").value);
      let a;
      try { a = await post("/api/lab/advise", { rps }); } catch (e) { bad("#ad-out", e); return; }
      const r = a.recommendation;
      if (!r) {
        $("#ad-out").innerHTML = `<div class="notice bad">No measured configuration copes with ${a.rps} rps. ${a.closest ? `The best measured one is only safe up to ${a.closest.worst_ok_rps} rps (${esc(cfgText(a.closest.config))}).` : ""} The advisor will not extrapolate: run more sweeps first.</div>`;
        return;
      }
      const z = a.z3;
      $("#ad-out").innerHTML = `
        <div class="panel"><h3>Recommendation <span class="label-chip live">measured</span></h3><p><b>${esc(cfgText(r.config))}</b></p>
          <p class="small">Met the SLO up to ${r.worst_ok_rps} rps in its worst run (best ${r.best_ok_rps}), ${r.repeats} run(s), headroom ${r.headroom_rps} rps.${r.repeats < 2 ? ' <span class="fz-chip warn">measured once: low confidence</span>' : ""}</p>
          <p class="tiny muted">${esc(a.note)} ${a.configs_measured} configurations measured.</p></div>
        <div class="panel"><h3>Z3 check <span class="label-chip model">verified in model</span></h3><p class="small"><b>${esc(z.result)}</b> across all traffic from 0 to ${a.rps} rps (${z.rules_checked} rules checked, ${z.rules_skipped.length} skipped for knobs the testbed lacks).</p>
          ${z.violations.map((v) => `<div class="tiny"><code>${esc(v.rule)}</code> fires at ${Math.round(v.counterexample_rps)} rps</div>`).join("")}<p class="tiny muted">The rules were learned on simulated data, so this is a sanity check, not evidence about the testbed.</p></div>
        <button class="btn" id="ad-validate">Apply and load-test at ${a.rps} rps</button><div id="ad-result"></div>`;
      $("#ad-validate").addEventListener("click", async (ev) => {
        const say = (m) => { const el = $("#ad-result"); if (el) el.innerHTML = `<div class="notice">${esc(m)}</div>`; };
        ev.target.disabled = true;
        try {
          say("Restarting the testbed with this configuration…");
          const s = await post("/api/testbed/apply", r.config);
          if (s.state !== "running") throw new Error(`Testbed is ${s.state}: ${s.last_error || ""}`);
          const t = await runSteady(a.rps, say), m = stepOf(t);
          const ok = m.meets_slo === true;
          $("#ad-result").innerHTML = `<div class="notice ${ok ? "good" : "bad"}"><b>${ok ? "Validated on testbed: SLO met." : "Failed on testbed: SLO not met."}</b> checkout p95 ${m.checkout_p95_ms ?? "–"} ms, errors ${m.error_pct ?? "–"}%${m.client_saturated ? " (load generator saturated, treat with caution)" : ""}. One 15 s run.</div>`;
        } catch (e) { bad("#ad-result", e); } finally { ev.target.disabled = false; }
      });
    });
  }

  // ------------------------------------------------------------ 4. prediction vs reality
  async function predictPage() {
    view.innerHTML = `<section class="card"><h2>Predict first, then measure</h2>
      <p class="muted small">The model forecasts checkout p95 for the testbed's current configuration, then a real test checks it.</p>
      <div class="inline-form"><label class="field"><label for="pr-rps">Requests per second</label><input id="pr-rps" type="number" min="1" max="800" value="100"></label><button class="btn" id="pr-go">Predict, then test</button></div><div id="pr-live"></div></section>
      <section class="card"><h2>Scorecard on past runs <span class="label-chip live">testbed</span></h2><div class="muted small">History replayed in time order: each sweep is predicted only from sweeps that started before it.</div><div id="pr-score"><div class="muted small">Replaying history…</div></div></section>`;
    $("#pr-go").addEventListener("click", async (ev) => {
      const rps = Number($("#pr-rps").value);
      const say = (m, extra) => { const el = $("#pr-live"); if (el) el.innerHTML = `${extra || ""}<div class="notice">${esc(m)}</div>`; };
      ev.target.disabled = true;
      try {
        const f = await post("/api/lab/predict", { rps });
        if (!f.available) throw new Error(f.reason);
        const card = `<div class="panel"><h3>Forecast (made before the test)</h3><p><b>${f.p95_ms} ms</b>, 95% interval ${f.lo_ms}–${f.hi_ms} ms → predicts SLO <b>${f.predicts_violation ? "violated" : "met"}</b></p><div class="tiny muted">${f.history_sweeps} past sweeps, ${f.sweeps_with_this_config} with this exact configuration.</div></div>`;
        say("Starting the test…", card);
        const t = await runSteady(rps, (m) => say(m, card)), m = stepOf(t), actual = m.checkout_p95_ms;
        const inside = actual >= f.lo_ms && actual <= f.hi_ms, right = (actual > f.slo_ms) === f.predicts_violation;
        $("#pr-live").innerHTML = `${card}<div class="notice ${right ? "good" : "bad"}"><b>Measured ${actual ?? "–"} ms.</b> SLO call ${right ? "correct" : "wrong"}; ${inside ? "inside" : "outside"} the predicted interval.${m.client_saturated ? " Load generator saturated: do not count this one." : ""}</div>`;
      } catch (e) { bad("#pr-live", e); } finally { ev.target.disabled = false; }
    });
    let s;
    try { s = await api("/api/lab/scorecard"); } catch (e) { bad("#pr-score", e); return; }
    if (!$("#pr-score")) return;
    const m = s.summary;
    if (!m.n) { $("#pr-score").innerHTML = `<div class="notice">Not enough sweeps yet.</div>`; return; }
    const lo = Math.log10(Math.max(1, Math.min(...s.points.map((p) => Math.min(p.p95_ms, p.actual_ms))))) - 0.1;
    const hi = Math.log10(Math.max(...s.points.map((p) => Math.max(p.p95_ms, p.actual_ms)))) + 0.1;
    const X = (v) => 50 + ((Math.log10(Math.max(v, 1)) - lo) / (hi - lo)) * 330, Y = (v) => 350 - ((Math.log10(Math.max(v, 1)) - lo) / (hi - lo)) * 330;
    const ticks = [1, 10, 100, 1000, 10000].filter((v) => Math.log10(v) >= lo && Math.log10(v) <= hi);
    $("#pr-score").innerHTML = `<div class="th-head">
        <div class="th-stat"><div class="n">${pct(m.slo_correct)}</div><div class="l">correct “will it break the SLO?” calls, ${m.n} predictions</div></div>
        <div class="th-stat"><div class="n">${pct(m.baseline_correct)}</div><div class="l">same score for a naive guess (the commoner past outcome)</div></div>
        <div class="th-stat"><div class="n">${m.violations_caught} / ${m.violations}</div><div class="l">real SLO violations it predicted in advance</div></div>
        <div class="th-stat"><div class="n">${pct(m.interval_coverage)}</div><div class="l">measured values inside the 95% interval (ideal 95%)</div></div>
        <div class="th-stat"><div class="n">×${m.median_ratio_error}</div><div class="l">median factor between predicted and measured p95</div></div></div>
      <svg viewBox="0 0 400 390" class="scatter" role="img" aria-label="Predicted against measured p95">
        ${ticks.map((v) => `<text x="${X(v)}" y="366" text-anchor="middle">${v}</text><text x="44" y="${Y(v) + 4}" text-anchor="end">${v}</text>`).join("")}
        <path d="M50 350H380M50 350V20" class="axis"/><path d="M50 350L380 20" class="ideal"/>
        <path d="M${X(s.slo_ms)} 350V20M50 ${Y(s.slo_ms)}H380" class="slo"/>
        ${s.points.map((p) => `<circle cx="${X(p.actual_ms)}" cy="${Y(p.p95_ms)}" r="3.5" class="${p.slo_correct ? "good" : "bad"}"><title>${p.rps} rps: predicted ${p.p95_ms} ms, measured ${p.actual_ms} ms</title></circle>`).join("")}
        <text x="215" y="385" text-anchor="middle">measured p95 (ms, log)</text><text transform="translate(12 185) rotate(-90)" text-anchor="middle">predicted p95 (ms, log)</text></svg>
      <p class="tiny muted">Dashed diagonal = perfect prediction; red lines = ${s.slo_ms} ms SLO; red dots = wrong SLO call. On configurations never seen before: ${pct(m.new_config_slo_correct)} correct over ${m.new_config_n} predictions. Load-generator-saturated steps are excluded. Compare the first two numbers: the gap is what the model adds over guessing.</p>`;
  }

  // ------------------------------------------------------------ 5. transfer
  async function transferPage() {
    view.innerHTML = `<section class="card"><div class="card-head"><div><h2>Does a Flutterzon limit hold on Myntra? <span class="label-chip live">testbed</span></h2>
      <div class="muted small">The same read-only prober lists products on one local backend of each app, raising traffic until the SLO breaks (at most 1600 rps), twice per app. Takes a few minutes and needs both apps running.</div></div>
      <div class="head-actions"><button class="btn" id="tr-run">Run comparison</button></div></div><div id="tr-out"><div class="muted small">Loading…</div></div></section>`;
    function show(r) {
      if (!$("#tr-out")) return;
      if (!r) { $("#tr-out").innerHTML = `<div class="notice">Not run yet.</div>`; return; }
      const b = (x) => (x.first_bad == null ? `no violation up to ${x.tested_max ?? "–"} rps` : `breaks in (${x.last_ok ?? 0}, ${x.first_bad}] rps`);
      $("#tr-out").innerHTML = `<div class="notice"><b>Result: ${esc(r.overall)}</b></div>
        <table class="t"><tr><th>Repeat</th><th>Flutterzon</th><th>Myntra</th><th>Verdict</th></tr>${r.comparisons.map((c, i) => `<tr><td>${i + 1}</td><td>${b(r.apps.flutterzon.runs[i].bound)}</td><td>${b(r.apps.myntra.runs[i].bound)}</td><td><b>${esc(c.verdict)}</b><div class="tiny muted">${esc(c.why)}</div></td></tr>`).join("")}</table>
        ${Object.values(r.apps).map((a) => `<div class="panel"><h3>${esc(a.label)}</h3><div class="tiny muted"><code>${esc(a.path)}</code> · ${a.runs[0].steps[0].items} products, ${a.runs[0].steps[0].payload_bytes} bytes per response</div><table class="t"><tr><th>Repeat</th><th>rps</th><th>p95</th><th>Control p95</th><th>Errors</th><th></th></tr>
          ${a.runs.flatMap((run, i) => run.steps.map((s) => `<tr><td>${i + 1}</td><td>${s.offered_rps}</td><td>${s.p95_ms} ms</td><td>${s.control_p95_ms} ms</td><td>${s.error_pct}%</td><td>${s.client_saturated ? '<span class="fz-chip warn">prober limit</span>' : s.meets_slo ? '<span class="fz-chip ok">ok</span>' : '<span class="fz-chip violated">violated</span>'}</td></tr>`)).join("")}</table></div>`).join("")}
        <p class="tiny muted">${esc(r.label)}; ${new Date(r.created_at * 1000).toLocaleString()}. The two endpoints return different data of different sizes, so this compares the apps as built, not identical work. Each step is first run against a trivial control server; if the prober cannot handle that load the step is ignored.</p>`;
    }
    $("#tr-run").addEventListener("click", async (ev) => {
      ev.target.disabled = true;
      $("#tr-out").innerHTML = `<div class="notice">Probing both apps…</div>`;
      try { show(await post("/api/lab/transfer/run")); } catch (e) { bad("#tr-out", e); } finally { ev.target.disabled = false; }
    });
    try { show((await api("/api/lab/transfer")).result); } catch (e) { bad("#tr-out", e); }
  }

  // ------------------------------------------------------------ verified checkout
  async function formalPage() {
    view.innerHTML = `<section class="card"><h2>Can the checkout lose money? <span class="label-chip model">model checked</span></h2>
      <p class="muted small">The checkout was written down in TLA+ and the TLC checker tried every ordering of steps, crashes and lost messages, within small limits.</p><div id="fm-body"><div class="muted small">Loading…</div></div></section>
      <section class="card"><div class="card-head"><div><h2>Now on the real code <span class="label-chip live">runs now</span></h2><div class="muted small">Runs the fault-injection tests: lost requests, lost replies, crashes and duplicates against the actual services, in process.</div></div>
      <div class="head-actions"><button class="btn" id="fm-run">Run the fault tests</button></div></div><div id="fm-run-out"></div></section>`;
    $("#fm-run").addEventListener("click", async (ev) => {
      ev.target.disabled = true;
      $("#fm-run-out").innerHTML = `<div class="notice">Injecting faults…</div>`;
      try {
        const r = await post("/api/lab/formal/replay");
        const random = r.results.filter((t) => t.test.includes("random_faults")), rest = r.results.filter((t) => !t.test.includes("random_faults"));
        const words = (t) => t.replace(/^test_/, "").replace(/_/g, " ");
        $("#fm-run-out").innerHTML = `<div class="notice ${r.ok ? "good" : "bad"}"><b>${r.results.filter((t) => t.outcome === "PASSED").length} of ${r.results.length} tests passed.</b></div>
          <table class="t"><tr><th>Scenario</th><th>Result</th></tr>${rest.map((t) => `<tr><td>${esc(words(t.test))}</td><td><span class="fz-chip ${t.outcome === "PASSED" ? "ok" : "violated"}">${t.outcome.toLowerCase()}</span></td></tr>`).join("")}
          <tr><td>New checkout, random faults, three buyers and two units</td><td>${random.filter((t) => t.outcome === "PASSED").length} / ${random.length} random runs passed</td></tr></table>
          <p class="tiny muted">The two “original checkout” tests pass when the bug is reproduced.</p>`;
      } catch (e) { bad("#fm-run-out", e); } finally { ev.target.disabled = false; }
    });
    let d;
    try { d = await api("/api/lab/formal"); } catch (e) { bad("#fm-body", e); return; }
    if (!$("#fm-body")) return;
    const ACTION = { "Initial predicate": "Start", ReserveAtomic: "Stock reserved", ReserveCheck: "Stock checked", ReserveWrite: "Stock written", Pay: "Payment step", PublishOrder: "Order queued", Deduct: "Stock deducted", Consume: "Order saved", LoseQueued: "Queued order lost", Retry: "Customer retries" };
    const values = (state, name) => {
      const line = state.split("\n").find((l) => l.startsWith(`/\\ ${name} = `));
      return line ? line.slice(line.indexOf("= ") + 2).replace(/o(\d) :> /g, "buyer $1: ").replace(/ @@ /g, ", ").replace(/[()"]/g, "") : "–";
    };
    const row = (c) => `<tr><td>${esc(c.question)}</td><td>${c.holds ? '<span class="fz-chip ok">holds</span>' : '<span class="fz-chip violated">violated</span>'}</td><td class="tiny muted">${(c.distinct_states || 0).toLocaleString()} states</td></tr>`;
    const group = (title, pick, note) => `<div class="panel"><h3>${title}</h3><table class="t">${d.checks.filter((c) => pick(c.id)).map(row).join("")}</table>${note ? `<div class="tiny muted">${note}</div>` : ""}</div>`;
    const traces = d.checks.filter((c) => c.id.startsWith("naive") && !c.holds);
    $("#fm-body").innerHTML = group("Original checkout", (i) => i.startsWith("naive"))
      + group("Repaired checkout", (i) => i === "saga-safety" || i === "saga-liveness", "Safety: never two charges, never oversold, a finished order is paid once, a cancelled one is refunded with stock returned.")
      + group("Checks on the check (these should be violated)", (i) => i.startsWith("saga-reaches") || i.startsWith("mutant"), "They show success and cancellation are really reachable, and that removing duplicate protection is detected.")
      + `<div class="panel"><h3>Replay a failure, step by step</h3><select id="fm-trace" aria-label="Failure">${traces.map((c, i) => `<option value="${i}">${esc(c.question)}</option>`).join("")}</select><div id="fm-steps" class="scroll-x"></div></div>
      <p class="tiny muted">${esc(d.label)}. Limits and exclusions are listed in <code>formal/README.md</code>.</p>`;
    const show = () => {
      const c = traces[Number($("#fm-trace").value)];
      $("#fm-steps").innerHTML = `<table class="t"><tr><th>#</th><th>What happens</th><th>Next step</th><th>Charges</th><th>Stock free</th><th>Reserved</th><th>Orders saved</th><th>Faults</th></tr>
        ${c.trace.map((s, i) => `<tr><td>${i + 1}</td><td><b>${esc(ACTION[s.action] || s.action)}</b></td>${["pc", "charges", "available", "reserved", "placed", "faults"].map((n) => `<td class="tiny">${esc(values(s.state, n))}</td>`).join("")}</tr>`).join("")}</table>`;
    };
    $("#fm-trace").addEventListener("change", show);
    show();
  }

  // ------------------------------------------------------------ log intelligence
  // Real log lines from both apps, refreshed every second.
  function liveLogs() {
    let cursor = "", busy = false, rows = [], paused = false;
    const nice = (s) => esc(String(s).replace(/_/g, " "));
    const chip = { ok: "ok", warn: "warn", problem: "violated", change: "" };
    function draw() {
      const box = $("#lv-rows"); if (!box) return;
      const site = $("#lv-site").value, quiet = $("#lv-quiet").checked, only = $("#lv-problems").checked;
      const shown = rows.filter((e) => (!site || e.service.startsWith(site)) && !(quiet && (e.probe || e.static) && e.severity === "ok") && !(only && e.severity === "ok")).slice(0, 120);
      box.innerHTML = shown.length ? `<table class="t"><tr><th>Time</th><th>Site</th><th>Label</th><th>What happened</th><th></th></tr>${shown.map((e) => `<tr class="lv-${e.severity}"><td class="tiny">${e.ts ? new Date(e.ts).toLocaleTimeString() : "–"}</td>
        <td class="tiny">${e.service.startsWith("myntra") ? "Myntra" : "Flutterzon"} :${e.port}</td><td><span class="fz-chip ${chip[e.severity]}">${nice(e.label)}</span></td><td class="tiny"><code>${esc(e.text)}</code></td>
        <td>${e.severity === "ok" || e.severity === "change" || e.text.includes("→") ? "" : `<button class="lv-ask" data-i="${rows.indexOf(e)}">Ask AI</button>`}</td></tr>`).join("")}</table>`
        : `<div class="muted small">Nothing yet. Browse either website, or change something on the Inject page.</div>`;
      // Early warning: the same problem three times within a minute on one site.
      const recent = {}, now = Date.now();
      rows.forEach((e) => { if ((e.severity === "problem" || e.severity === "warn") && e.ts && now - new Date(e.ts) < 60000) { const k = `${e.service.split("-")[0]}: ${e.label}`; recent[k] = (recent[k] || 0) + 1; } });
      const alerts = Object.entries(recent).filter(([, n]) => n >= 3);
      $("#lv-alerts").innerHTML = alerts.map(([k, n]) => `<div class="notice bad"><b>Warning:</b> ${nice(k)} × ${n} in the last minute</div>`).join("");
    }
    async function tick() {
      if (busy || paused) return; busy = true;
      try {
        const d = await api(`/api/lab/logs/live?cursor=${encodeURIComponent(cursor)}`);
        if (!$("#lv-rows")) return;
        cursor = JSON.stringify(d.cursor);
        const fresh = d.entries.slice().reverse();
        rows = fresh.concat(rows).slice(0, 600);
        const down = d.backends.filter((b) => !b.up);
        $("#lv-backends").innerHTML = d.backends.map((b) => `<span class="fz-chip ${b.up ? "ok" : "violated"}">${b.service.split("-")[0]} :${b.port} ${b.up ? "up" : "DOWN"}</span>`).join(" ")
          + (down.length ? `<div class="notice bad"><b>${down.length} backend(s) not responding.</b> A stopped process writes no log line, so this comes from a direct check.</div>` : "");
        if (fresh.length || !rows.length) draw();
      } catch (e) { bad("#lv-rows", e); } finally { busy = false; }
    }
    $("#lv-mail").addEventListener("click", async (ev) => {
      const site = $("#lv-site").value, out = $("#lv-mail-out"), button = ev.target;
      if (!confirm(`Email the latest logs for ${site || "both sites"} to your alert recipients now?`)) return;
      button.disabled = true;
      out.innerHTML = `<div class="notice">Sending…</div>`;
      try {
        const r = await post("/api/lab/logs/mail", { site });
        out.innerHTML = `<div class="notice ${r.sent ? "good" : "bad"}"><b>${r.sent ? "Mail sent" : "Not sent"}</b>: ${esc(r.outcome)} · ${r.lines} log lines · ${esc(r.problem.replace(/_/g, " "))}</div>`;
      } catch (e) { bad("#lv-mail-out", e); } finally { button.disabled = false; }
    });
    $("#lv-pause").addEventListener("click", (ev) => { paused = !paused; ev.target.textContent = paused ? "Resume" : "Pause"; });
    ["#lv-site", "#lv-quiet", "#lv-problems"].forEach((id) => $(id).addEventListener("change", draw));
    $("#lv-rows").addEventListener("click", (ev) => {
      const b = ev.target.closest(".lv-ask"); if (!b) return;
      const e = rows[Number(b.dataset.i)]; if (!e) return;
      $("#lg-line").value = e.text; $("#lg-go").click(); $("#lg-line").scrollIntoView({ behavior: "smooth", block: "center" });
    });
    every(tick, 1000);
    tick();
  }

  async function logsPage() {
    view.innerHTML = `<section class="card"><div class="card-head"><div><h2>Live from your websites <span class="label-chip live">real logs</span></h2>
        <div class="muted small">New lines from Flutterzon and Myntra, about a second after they happen. Labelled on this laptop from status codes and timings.</div></div>
        <div class="head-actions"><select id="lv-site" aria-label="Site"><option value="">Both sites</option><option value="flutterzon">Flutterzon</option><option value="myntra">Myntra</option></select><button class="btn" id="lv-pause">Pause</button><button class="btn" id="lv-mail">Email these logs</button></div></div><div id="lv-mail-out"></div>
      <label class="tiny"><input type="checkbox" id="lv-quiet" checked> hide healthy automatic checks and page files</label> &nbsp; <label class="tiny"><input type="checkbox" id="lv-problems"> only warnings, problems and changes</label>
      <div id="lv-backends" style="margin:8px 0"></div><div id="lv-alerts"></div><div id="lv-rows" class="scroll-x lv-box"><div class="muted small">Connecting…</div></div></section>
      <section class="card"><h2>Try a log line <span class="label-chip live">runs now</span></h2>
      <p class="muted small">Regex first, then similarity to known examples (BERT), then a Groq LLM. If it reaches the LLM, numbers, addresses and IDs are masked before the line is sent to Groq. Do not paste real secrets.</p>
      <div class="inline-form"><label class="field" style="flex:1;min-width:240px"><label for="lg-line">Log line</label><input id="lg-line" maxlength="500" value="write rejected because the filesystem ran out of room"></label><button class="btn" id="lg-go">Classify</button></div><div id="lg-one"></div></section>
      <section class="card"><h2>How well the three stages do <span class="label-chip model">synthetic logs</span></h2><div id="lg-body"><div class="muted small">Loading…</div></div></section>`;
    const name = (s) => esc(String(s || "unclassified").replace(/_/g, " "));
    const WAY = { regex: "regex rule", cluster: "BERT + DBSCAN cluster", similarity: "similar to a known example", llm: "Groq LLM", unclassified: "not classified" };
    $("#lg-go").addEventListener("click", async (ev) => {
      ev.target.disabled = true;
      $("#lg-one").innerHTML = `<div class="notice">Classifying… (loading the model takes a few seconds)</div>`;
      try {
        const r = await post("/api/lab/logs/classify", { line: $("#lg-line").value });
        $("#lg-one").innerHTML = `<div class="notice ${r.label === "unknown" ? "bad" : "good"}"><b>${name(r.label)}</b> · decided by ${WAY[r.by] || esc(r.by)}${r.nearest ? ` · closest known: “${esc(r.nearest)}”` : ""}${r.error ? ` · ${esc(r.error)}` : ""}</div>`;
      } catch (e) { bad("#lg-one", e); } finally { ev.target.disabled = false; }
    });
    liveLogs();
    let d;
    try { d = await api("/api/lab/logs"); } catch (e) { bad("#lg-body", e); return; }
    if (!$("#lg-body")) return;
    const p = d.prediction, h = d.handled_by, real = d.real_logs || {};
    $("#lg-body").innerHTML = `<p class="small">${d.lines.toLocaleString()} test lines (${d.unique_messages} distinct after masking). “New wordings” are phrasings that no rule, tuning step or LLM example ever saw.</p>
      <div class="scroll-x"><table class="t"><tr><th>Stages used</th><th>Lines labelled</th><th>Correct when labelled</th><th>Correct overall</th><th>Correct on new wordings</th></tr>
        ${d.stages.map((s) => `<tr><td>${esc(s.name)}</td><td>${pct(s.coverage)}</td><td>${pct(s.precision)}</td><td><b>${pct(s.accuracy)}</b></td><td>${pct(s.unseen_accuracy)}</td></tr>`).join("")}</table></div>
      <div class="th-head">${["regex", "cluster", "llm", "unclassified"].map((k) => `<div class="th-stat"><div class="n">${h[k] || 0}</div><div class="l">lines handled by ${WAY[k]}</div></div>`).join("")}</div>
      <p class="tiny muted">LLM: ${esc(d.llm.model || "–")}, ${d.llm.unique_messages} distinct messages in ${d.llm.requests} requests (${(d.llm.tokens || 0).toLocaleString()} tokens)${d.llm.error ? ` · ${esc(d.llm.error)}` : ""}. Embeddings: ${esc(d.embedding_model)}. DBSCAN eps ${d.eps}, chosen on separate development logs.</p>
      <div class="panel"><h3>Early warning</h3><p class="small">Rule: ${esc(p.rule)}. Predicted <b>${p.predicted} of ${p.incidents}</b> simulated failures, with ${p.false_alarms} false alarms out of ${p.alerts} alerts; median warning ${p.median_lead_s} seconds ahead.</p>
        <p class="tiny muted">The build-up before each failure was put into the synthetic logs on purpose, so this shows the predictor can pick it up, not that real failures give this much notice.</p></div>
      <div class="panel"><h3>What each stage decided</h3><select id="lg-by" aria-label="Stage"><option value="cluster">BERT + DBSCAN</option><option value="llm">Groq LLM</option><option value="regex">Regex</option></select><div id="lg-rows" class="scroll-x"></div></div>
      <div class="panel"><h3>Your apps' own log files</h3><p class="small">${(real.lines || 0).toLocaleString()} lines, ${real.unique_messages || 0} distinct. Regex only: ${Object.entries(real.regex || {}).map(([k, v]) => `${name(k)} ${v}`).join(" · ")}.</p><p class="tiny muted">No correct answers exist for these, so no accuracy is claimed. They were not sent to Groq.</p></div>
      <p class="tiny muted">${esc(d.label)}. The same author wrote the log templates and the rules, which flatters the results. Reproduce: <code>python scripts/run_log_pipeline.py</code>.</p>`;
    const rows = () => {
      const by = $("#lg-by").value;
      $("#lg-rows").innerHTML = `<table class="t"><tr><th>Message (masked)</th><th>Predicted</th><th>Truth</th><th>Lines</th></tr>${d.samples.filter((s) => s.by === by).slice(0, 40).map((s) => `<tr><td class="tiny"><code>${esc(s.text)}</code></td><td><span class="fz-chip ${s.predicted === s.truth ? "ok" : "violated"}">${name(s.predicted)}</span></td><td class="tiny">${name(s.truth)}</td><td>${s.lines}</td></tr>`).join("")}</table>`;
    };
    $("#lg-by").addEventListener("change", rows);
    rows();
  }

  return { logsPage, formalPage, thesisPage, mapPage, advisorPage, predictPage, transferPage };
};
