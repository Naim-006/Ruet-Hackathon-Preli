'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { createServer } = require('../src/server');

let base;
let server;
test.before(async () => {
  server = createServer();
  await new Promise((r) => server.listen(0, r));
  base = `http://127.0.0.1:${server.address().port}`;
});
test.after(() => server.close());

let sid = 0;
const newSid = () => `T-${process.pid}-${++sid}`;
const ts = (min) => {
  const d = new Date(Date.UTC(2026, 11, 10, 16, 30) + min * 60000); // 22:30 Dhaka + min
  const p = (n) => String(n).padStart(2, '0');
  const local = new Date(d.getTime() + 6 * 3600000);
  return `${local.getUTCFullYear()}-${p(local.getUTCMonth() + 1)}-${p(local.getUTCDate())}T${p(local.getUTCHours())}:${p(local.getUTCMinutes())}:00+06:00`;
};
const cust = (id, extra = {}) => ({ id, segment: 'SALARIED', age_band: '26-35', avg_monthly_out: 30000, home_geo: 'Rajshahi', account_age_days: 1000, last_active_days: 1, ...extra });

async function post(body, raw) {
  const r = await fetch(`${base}/decide`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: raw !== undefined ? raw : JSON.stringify(body) });
  return { status: r.status, body: await r.json() };
}

function start(session, rules, opts = {}) {
  return post({
    session_id: session, seq: 1, type: 'SESSION_START', ts: ts(0), received_at: ts(0),
    config: {
      night_start: ts(0), night_end: ts(300), hold_capacity_per_hour: opts.cap ?? 5, gap_timeout_ms: opts.gap ?? 300,
      accounts: opts.accounts || [
        { account_id: 'A-1', customer_id: 'C-1', balance: 100000 },
        { account_id: 'A-2', customer_id: 'C-2', balance: 5000 },
      ],
      rules: { version: 'R', default: opts.default || { decision: 'APPROVE', reason: 'NONE' }, rules },
    },
  });
}
const transfer = (session, seq, min, amount, extra = {}) => ({
  session_id: session, seq, type: 'TRANSFER', ts: ts(min), received_at: ts(min), customer: cust('C-1'),
  account_id: 'A-1', amount, rail: 'NPSB', device_id: 'D-1', geo: 'Dhaka',
  counterparty: { account_id: 'X-9', bank: 'B', name: 'N', first_seen: null }, ...extra,
});
const ev = (session, seq, min, type, fields) => ({ session_id: session, seq, type, ts: ts(min), received_at: ts(min), ...fields });

test('health', async () => {
  const r = await fetch(`${base}/health`);
  assert.equal(r.status, 200);
  assert.deepEqual(await r.json(), { status: 'ok' });
});

test('validation errors', async () => {
  const s = newSid();
  assert.deepEqual(await post(null, '{bad'), { status: 400, body: { error: 'MALFORMED_JSON' } });
  assert.deepEqual(await post(null, '[1,2]'), { status: 400, body: { error: 'MALFORMED_JSON' } });
  assert.deepEqual((await post(transfer(s, 2, 1, 100))).body, { error: 'UNKNOWN_SESSION' });
  assert.equal((await start(s, [])).status, 200);
  const t = transfer(s, 2, 1, 100);
  assert.deepEqual((await post({ ...t, type: 'WIRE' })).body, { error: 'UNKNOWN_TYPE' });
  assert.deepEqual((await post({ ...t, amount: 0 })).body, { error: 'INVALID_FIELD' });
  assert.deepEqual((await post({ ...t, amount: 1.5 })).body, { error: 'INVALID_FIELD' });
  assert.deepEqual((await post({ ...t, amount: '100' })).body, { error: 'INVALID_FIELD' });
  assert.deepEqual((await post({ ...t, amount: null })).body, { error: 'MISSING_FIELD' });
  assert.deepEqual((await post({ ...t, rail: 'SWIFT' })).body, { error: 'INVALID_FIELD' });
  assert.deepEqual((await post({ ...t, ts: '2026-12-10 22:31:00' })).body, { error: 'INVALID_FIELD' });
  const { device_id, ...noDev } = t; // eslint-disable-line no-unused-vars
  assert.deepEqual((await post(noDev)).body, { error: 'MISSING_FIELD' });
  assert.deepEqual((await post({ ...t, account_id: 'A-404' })).body, { error: 'UNKNOWN_ACCOUNT' });
  assert.deepEqual((await post({ ...t, rail: 'INTERNAL', counterparty: { ...t.counterparty, account_id: 'A-404' } })).body, { error: 'UNKNOWN_ACCOUNT' });
  // Invalid events do not take the seq's turn: the valid one is processed now.
  const ok = await post(t);
  assert.equal(ok.status, 200);
  assert.equal(ok.body.balance_after, 99900);
});

test('duplicates, payload mismatch, stale seq after gap', async () => {
  const s = newSid();
  await start(s, [], { gap: 200 });
  const a = await post(transfer(s, 2, 1, 1000));
  const dup = await post({ ...transfer(s, 2, 1, 1000), received_at: ts(2) });
  assert.deepEqual(dup, a);
  assert.deepEqual(await post(transfer(s, 2, 1, 2000)), { status: 409, body: { error: 'PAYLOAD_MISMATCH' } });
  // seq 3 is lost; seq 4 waits for the gap timeout and is then processed.
  const t0 = Date.now();
  const r4 = await post(transfer(s, 4, 5, 1000));
  assert.ok(Date.now() - t0 >= 150);
  assert.equal(r4.body.balance_after, 98000);
  assert.deepEqual(await post(transfer(s, 3, 3, 1000)), { status: 409, body: { error: 'STALE_SEQ' } });
});

test('two consecutive lost events cost one gap timeout, not two', async () => {
  const s = newSid();
  await start(s, [], { gap: 300 });
  const t0 = Date.now();
  const r = await post(transfer(s, 4, 4, 1000)); // seqs 2 and 3 never arrive
  const took = Date.now() - t0;
  assert.ok(took >= 250 && took < 550, `took ${took} ms`);
  assert.equal(r.body.balance_after, 99000);
  assert.deepEqual((await post(transfer(s, 2, 2, 1000))).body, { error: 'STALE_SEQ' });
  assert.deepEqual((await post(transfer(s, 3, 3, 1000))).body, { error: 'STALE_SEQ' });
});

test('out-of-order wave is applied in seq order', async () => {
  const s = newSid();
  await start(s, [], { gap: 2000 });
  const p5 = post(transfer(s, 5, 5, 1000));
  const p4 = post(transfer(s, 4, 4, 1000));
  const p3 = post(transfer(s, 3, 3, 1000));
  await new Promise((r) => setTimeout(r, 30));
  const p2 = post(transfer(s, 2, 2, 1000));
  const [r2, r3, r4, r5] = await Promise.all([p2, p3, p4, p5]);
  assert.deepEqual([r2, r3, r4, r5].map((r) => r.body.balance_after), [99000, 98000, 97000, 96000]);
});

test('rush: concurrent withdrawals never overdraw', async () => {
  const s = newSid();
  await start(s, [], { accounts: [{ account_id: 'A-1', customer_id: 'C-1', balance: 10000 }] });
  const reqs = [];
  for (let i = 0; i < 30; i++) reqs.push(post(transfer(s, 2 + i, 1 + i, 1000)));
  const rs = await Promise.all(reqs);
  assert.equal(rs.filter((r) => r.body.decision === 'APPROVE').length, 10);
  assert.equal(rs.filter((r) => r.body.reason_codes[0] === 'INSUFFICIENT_FUNDS').length, 20);
  assert.equal(rs[29].body.balance_after, 0);
});

test('hold, capacity, verdicts, confirmed fraud, freeze, internal transfers', async () => {
  const s = newSid();
  const rules = [
    { id: 'R-A', priority: 1, enabled: true, text: 'If the analysts have confirmed this payee as a fraudster, decline it as mule activity, freeze the account, and don\'t check any further rules.' },
    { id: 'R-B', priority: 2, enabled: true, text: 'Hold it for the analysts as a social engineering scam when the amount is at least 20000 Taka, and keep checking the rest.' },
  ];
  await start(s, rules, { cap: 1 });
  const h = await post(transfer(s, 2, 1, 20000));
  assert.equal(h.body.decision, 'HOLD');
  assert.equal(h.body.balance_after, 80000);
  assert.deepEqual(h.body.facts, { 'counterparty.confirmed_fraud': false });
  // Capacity 1 per hour: next HOLD becomes APPROVE.
  const c = await post(transfer(s, 3, 2, 20000, { counterparty: { account_id: 'X-1', bank: 'B', name: 'N', first_seen: '2026-01-01' } }));
  assert.equal(c.body.decision, 'APPROVE');
  assert.deepEqual(c.body.reason_codes, ['HOLD_CAPACITY_EXCEEDED']);
  assert.deepEqual(c.body.matched_rules, ['R-B']);
  assert.equal(c.body.balance_after, 60000);
  // FRAUD verdict releases the hold and marks payee X-9.
  await post(ev(s, 4, 3, 'ANALYST_VERDICT', { ref_seq: 2, verdict: 'FRAUD' }));
  // Repeated verdict changes nothing.
  await post(ev(s, 5, 4, 'ANALYST_VERDICT', { ref_seq: 2, verdict: 'LEGIT' }));
  const f = await post(transfer(s, 6, 5, 100));
  assert.equal(f.body.decision, 'DECLINE');
  assert.deepEqual(f.body.actions, [{ type: 'FREEZE', account_id: 'A-1' }]);
  assert.equal(f.body.balance_after, 80000);
  const z = await post(transfer(s, 7, 6, 100, { counterparty: { account_id: 'X-2', bank: 'B', name: 'N', first_seen: null } }));
  assert.deepEqual(z.body.reason_codes, ['ACCOUNT_FROZEN']);
  // Money in is credited into a frozen account.
  const sal = await post(ev(s, 8, 7, 'SALARY_CREDIT', { customer: cust('C-1'), account_id: 'A-1', amount: 500, source: 'ACME' }));
  assert.equal(sal.body.decision, 'APPROVE');
  assert.equal(sal.body.balance_after, 80500);
});

test('internal transfer credits the receiver; LEGIT on a held internal transfer credits it', async () => {
  const s = newSid();
  const rules = [{ id: 'R-H', priority: 1, enabled: true, text: 'If the amount is more than 3000 Taka, hold it for the analysts as mule activity and keep checking the rest.' }];
  await start(s, rules);
  const internal = (seq, min, amount) => transfer(s, seq, min, amount, { rail: 'INTERNAL', counterparty: { account_id: 'A-2', bank: 'Byte City Bank', name: 'X', first_seen: null } });
  await post(internal(2, 1, 1000));
  const h = await post(internal(3, 2, 4000));
  assert.equal(h.body.decision, 'HOLD');
  const r = await post(ev(s, 4, 3, 'BILL_PAY', { customer: cust('C-2'), account_id: 'A-2', amount: 6000, biller_category: 'GAS' }));
  assert.equal(r.body.balance_after, 0); // 5000 + 1000 - 6000 (the held 4000 is not credited yet)
  await post(ev(s, 5, 4, 'ANALYST_VERDICT', { ref_seq: 3, verdict: 'LEGIT' }));
  const r2 = await post(ev(s, 6, 5, 'BILL_PAY', { customer: cust('C-2'), account_id: 'A-2', amount: 4000, biller_category: 'GAS' }));
  assert.equal(r2.body.decision, 'HOLD'); // credited 4000, and 4000 > 3000 is held
  assert.equal(r2.body.balance_after, 0);
});

test('features see history from before a RULES_UPDATE; facts list every enabled rule\'s facts', async () => {
  const s = newSid();
  await start(s, []);
  await post(ev(s, 2, 1, 'LOGIN', { customer: cust('C-1'), device_id: 'D-1', geo: 'Dhaka', success: false }));
  await post(ev(s, 3, 2, 'LOGIN', { customer: cust('C-1'), device_id: 'D-2', geo: 'Dhaka', success: false }));
  await post(ev(s, 4, 3, 'RULES_UPDATE', {
    rules: {
      version: 'R2', default: { decision: 'APPROVE', reason: 'NONE' }, rules: [
        { id: 'X1', priority: 5, enabled: true, text: 'If the number of different devices this customer logged in from in the 60 minutes before this one is 2 or more, hold it for the analysts as an account takeover and keep checking the rest.' },
        { id: 'X0', priority: 5, enabled: false, text: 'If the account balance is less than 1 Taka, decline it as mule activity and keep checking the rest.' },
        { id: 'X2', priority: 9, enabled: true, text: 'If the customer\'s risk score is more than 80, decline it as an account takeover, and don\'t check any further rules.' },
      ],
    },
  }));
  const r = await post(transfer(s, 5, 4, 100));
  assert.equal(r.body.decision, 'HOLD');
  assert.deepEqual(r.body.matched_rules, ['X1']);
  assert.deepEqual(r.body.facts, { 'f.devices_60m': 2 });
});

test('422 on a rule text without an outcome keeps the night going with the default', async () => {
  const s = newSid();
  const r = await start(s, [{ id: 'Q', priority: 1, enabled: true, text: 'Something unintelligible.' }], { default: { decision: 'HOLD', reason: 'NONE' } });
  assert.deepEqual(r, { status: 422, body: { error: 'COMPILATION_FAILED' } });
  const t = await post(transfer(s, 2, 1, 100));
  assert.equal(t.body.decision, 'HOLD');
  assert.deepEqual(await post(transfer(s, 2, 1, 100)), t);
});
