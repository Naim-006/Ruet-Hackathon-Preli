'use strict';
// Replays a night file (e.g. Night_Watch_Night_0.json) against the service over HTTP and
// compares every graded field. Usage: node test/replay.js [nightFile] [baseUrl]
// Without baseUrl an in-process server is started on a random port.

const fs = require('fs');
const path = require('path');
const { createServer } = require('../src/server');

const GRADED = ['decision', 'reason_codes', 'matched_rules', 'actions', 'balance_after'];

async function post(base, body) {
  const r = await fetch(`${base}/decide`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  return { status: r.status, body: await r.json() };
}

function compare(exp, got) {
  const diffs = [];
  if (exp.status !== got.status) diffs.push(`status ${got.status} != ${exp.status}`);
  if (exp.status !== 200) {
    if (JSON.stringify(exp.body) !== JSON.stringify(got.body)) diffs.push(`body ${JSON.stringify(got.body)} != ${JSON.stringify(exp.body)}`);
    return diffs;
  }
  for (const k of GRADED) {
    if (!(k in exp.body)) continue;
    if (JSON.stringify(exp.body[k]) !== JSON.stringify(got.body[k] === undefined ? null : got.body[k])) {
      diffs.push(`${k}: got ${JSON.stringify(got.body[k])} want ${JSON.stringify(exp.body[k])}`);
    }
  }
  for (const [k, v] of Object.entries(exp.body.facts || {})) {
    const g = got.body.facts ? got.body.facts[k] : undefined;
    if (JSON.stringify(v) !== JSON.stringify(g === undefined ? null : g)) diffs.push(`facts.${k}: got ${JSON.stringify(g)} want ${JSON.stringify(v)}`);
  }
  return diffs;
}

async function replay(file, base, sessionSuffix = '') {
  const night = JSON.parse(fs.readFileSync(file, 'utf8'));
  const dels = night.deliveries.map((d) => ({ ...d, event: { ...d.event, session_id: d.event.session_id + sessionSuffix } }));
  let pass = 0;
  let fail = 0;
  const report = [];
  let i = 0;
  while (i < dels.length) {
    const d = dels[i];
    if (d.wave === 'ooo') {
      // Collect the wave and send it concurrently, staggered, in the listed order.
      const block = [];
      while (i < dels.length && dels[i].wave === 'ooo' && dels[i].block === d.block) block.push(dels[i++]);
      const results = await Promise.all(block.map((b, k) => new Promise((res) => setTimeout(res, k * 50)).then(() => post(base, b.event))));
      block.forEach((b, k) => {
        const diffs = compare(b, results[k]);
        report.push({ seq: b.event.seq, type: b.event.type, wave: 'ooo', ok: diffs.length === 0, diffs });
        diffs.length ? fail++ : pass++;
      });
    } else {
      const got = await post(base, d.event);
      const diffs = compare(d, got);
      report.push({ seq: d.event.seq, type: d.event.type, wave: d.wave, ok: diffs.length === 0, diffs });
      diffs.length ? fail++ : pass++;
      i++;
    }
  }
  return { night: night.night, pass, fail, report };
}

async function main() {
  const file = process.argv[2] || path.join(__dirname, '..', 'Night_Watch_Night_0.json');
  let base = process.argv[3];
  let server;
  if (!base) {
    server = createServer();
    await new Promise((r) => server.listen(0, r));
    base = `http://127.0.0.1:${server.address().port}`;
  }
  const res = await replay(file, base, process.argv[3] ? `-${Date.now()}` : '');
  for (const r of res.report) console.log(`${r.ok ? 'PASS' : 'FAIL'} seq=${r.seq} ${r.type} (${r.wave})${r.diffs.length ? `  ${r.diffs.join('; ')}` : ''}`);
  console.log(`\n${res.night}: ${res.pass} passed, ${res.fail} failed`);
  if (server) server.close();
  process.exit(res.fail ? 1 : 0);
}

if (require.main === module) main();
module.exports = { replay };
