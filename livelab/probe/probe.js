#!/usr/bin/env node
/* Open-loop HTTP prober for localhost.  node probe.js <url> <rps> <seconds> [headersJson]
   Latency is measured from each request's *scheduled* time, so client-side queueing counts. */
const http = require('http');
const [url, rpsArg, secArg, headersArg] = process.argv.slice(2);
const target = new URL(url);
if (!['127.0.0.1', 'localhost'].includes(target.hostname)) { console.error('localhost targets only'); process.exit(2); }
const rps = Math.min(1600, Number(rpsArg));
const total = Math.floor(rps * Number(secArg));
const headers = headersArg ? JSON.parse(headersArg) : {};
const agent = new http.Agent({ keepAlive: true, maxSockets: 512 });
const latencies = [];
let sent = 0, done = 0, errors = 0, bytes = 0, maxLag = 0, lastSend = 0;
const start = performance.now();

function finish(scheduled, ok) {
  latencies.push(performance.now() - scheduled);
  if (!ok) errors++;
  if (++done === total) report();
}
function send(scheduled) {
  let settled = false;
  const settle = (ok) => { if (!settled) { settled = true; finish(scheduled, ok); } };
  const req = http.get(target, { agent, headers, timeout: 10000 }, (res) => {
    let size = 0;
    res.on('data', (c) => { size += c.length; });
    res.on('end', () => { bytes = size; settle(res.statusCode === 200); });
    res.on('error', () => settle(false));
  });
  req.on('timeout', () => req.destroy());
  req.on('error', () => settle(false));
}
function report() {
  latencies.sort((a, b) => a - b);
  const p95 = latencies[Math.min(latencies.length - 1, Math.floor(0.95 * latencies.length))];
  const sentRps = (total - 1) / Math.max((lastSend - start) / 1000, 1e-6);
  console.log(JSON.stringify({
    offered_rps: rps, requests: total, p95_ms: Math.round(p95 * 10) / 10,
    error_pct: Math.round((10000 * errors) / total) / 100, sent_rps: Math.round(sentRps * 10) / 10,
    max_send_lag_ms: Math.round(maxLag), payload_bytes: bytes,
  }));
  process.exit(0);
}
const timer = setInterval(() => {
  const now = performance.now();
  while (sent < total && start + (sent * 1000) / rps <= now) {
    const scheduled = start + (sent * 1000) / rps;
    maxLag = Math.max(maxLag, now - scheduled);
    lastSend = now;
    sent++;
    send(scheduled);
  }
  if (sent >= total) clearInterval(timer);
}, 2);
