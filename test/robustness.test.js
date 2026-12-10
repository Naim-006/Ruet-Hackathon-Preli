'use strict';
// Fuzzing (never a 500, never non-JSON) and a concurrent multi-night load test.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const { createServer } = require('../src/server');

let base;
let server;
test.before(async () => {
  server = createServer();
  await new Promise((r) => server.listen(0, r));
  base = `http://127.0.0.1:${server.address().port}`;
});
test.after(() => server.close());

async function post(body) {
  const r = await fetch(`${base}/decide`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: typeof body === 'string' ? body : JSON.stringify(body) });
  const text = await r.text();
  let json;
  assert.doesNotThrow(() => { json = JSON.parse(text); }, `non-JSON body: ${text}`);
  return { status: r.status, body: json };
}

const night0 = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'Night_Watch_Night_0.json'), 'utf8'));

// Deterministic PRNG so failures are reproducible.
function rng(seed) { let s = seed >>> 0; return () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 2 ** 32; }; }

function paths(obj, prefix = []) {
  const out = [];
  for (const [k, v] of Object.entries(obj)) {
    out.push([...prefix, k]);
    if (v && typeof v === 'object' && !Array.isArray(v)) out.push(...paths(v, [...prefix, k]));
  }
  return out;
}

test('fuzzed events never produce a 500 or a non-JSON body', async () => {
  const rand = rng(42);
  const weird = [null, '', 'x', -1, 0, 1.5, true, [], {}, '2026-13-40T99:99:99+06:00', 1e300];
  for (let round = 0; round < 300; round++) {
    const sid = `FZ-${round}`;
    const start = { ...night0.deliveries[0].event, session_id: sid };
    await post(start);
    const src = night0.deliveries[1 + Math.floor(rand() * (night0.deliveries.length - 1))].event;
    const ev = JSON.parse(JSON.stringify({ ...src, session_id: sid, seq: 2 }));
    const ps = paths(ev).filter((p) => p[0] !== 'session_id');
    const p = ps[Math.floor(rand() * ps.length)];
    let o = ev;
    for (let i = 0; i < p.length - 1; i++) o = o[p[i]];
    if (rand() < 0.3) delete o[p[p.length - 1]];
    else o[p[p.length - 1]] = weird[Math.floor(rand() * weird.length)];
    const r = await post(ev);
    assert.ok([200, 400, 409, 422].includes(r.status), `status ${r.status} for ${JSON.stringify(p)}: ${JSON.stringify(r.body)}`);
  }
  for (const raw of ['', 'null', '"str"', '42', '{"a":', '{}', '{"session_id":1}']) {
    const r = await post(raw);
    assert.equal(r.status, 400, raw);
  }
});

test('20 concurrent nights with bursts keep exact, isolated balances and low latency', async () => {
  const ts = (min) => {
    const d = new Date(Date.UTC(2026, 11, 10, 22, 30) + min * 60000);
    const p = (n) => String(n).padStart(2, '0');
    return `${d.getUTCFullYear()}-${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())}T${p(d.getUTCHours())}:${p(d.getUTCMinutes())}:00+06:00`;
  };
  const cust = { id: 'C-1', segment: 'GENERAL', age_band: '36-45', avg_monthly_out: 1000, home_geo: 'Dhaka', account_age_days: 50, last_active_days: 0 };
  const rules = [{ id: 'R1', priority: 1, enabled: true, text: 'If the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from this account in the 10 minutes before this one is 25 or more, decline it as mule activity and keep checking the rest.' }];
  const nights = Array.from({ length: 20 }, (_, n) => `LD-${n}`);
  let worst = 0;
  await Promise.all(nights.map(async (sid, n) => {
    await post({
      session_id: sid, seq: 1, type: 'SESSION_START', ts: ts(0), received_at: ts(0),
      config: { night_start: ts(0), night_end: ts(300), hold_capacity_per_hour: 5, gap_timeout_ms: 1500,
        accounts: [{ account_id: 'A-1', customer_id: 'C-1', balance: 20000 + n }],
        rules: { version: 'L', default: { decision: 'APPROVE', reason: 'NONE' }, rules } },
    });
    // A rush of 30 requests on the same account, sent all at once (in reverse order).
    const reqs = [];
    for (let i = 30; i >= 1; i--) {
      const t0 = Date.now();
      reqs[i] = post({
        session_id: sid, seq: 1 + i, type: 'BILL_PAY', ts: ts(i * 0.25 | 0), received_at: ts(i), customer: cust,
        account_id: 'A-1', amount: 1000, biller_category: 'GAS',
      }).then((r) => { worst = Math.max(worst, Date.now() - t0); return r; });
    }
    const rs = await Promise.all(reqs.slice(1));
    // 20000+n buys exactly 20 bills; the 26th onwards would also be declined by R1 but funds run out first.
    assert.equal(rs.filter((r) => r.body.decision === 'APPROVE').length, 20, sid);
    assert.equal(rs[29].body.balance_after, n, sid);
    assert.deepEqual(rs[29].body.reason_codes, ['INSUFFICIENT_FUNDS']);
  }));
  assert.ok(worst < 2000, `worst latency ${worst} ms`);
});
