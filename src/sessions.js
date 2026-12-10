'use strict';
// Per-night ordering, idempotency and gap handling (Problem Statement §6, §8.4).
// Node runs this on one thread and processEvent is synchronous, so every event of a
// night is applied atomically and in seq order.

const { validateEvent, MONEY_IN, MONEY_OUT } = require('./validate');
const { newSession, processEvent } = require('./engine');

const sessions = new Map();
const SESSION_IDLE_MS = 6 * 3600 * 1000;

// Canonical form of an event for duplicate detection. received_at is excluded: it is
// network metadata that "no rule and no pipeline step uses".
function canonical(v) {
  if (Array.isArray(v)) return `[${v.map(canonical).join(',')}]`;
  if (v && typeof v === 'object') {
    return `{${Object.keys(v).filter((k) => v[k] !== undefined).sort()
      .map((k) => `${JSON.stringify(k)}:${canonical(v[k])}`).join(',')}}`;
  }
  return JSON.stringify(v);
}
function hashOf(ev) {
  const { received_at, ...rest } = ev; // eslint-disable-line no-unused-vars
  return canonical(rest);
}

function err(status, code) { return { status, body: { error: code } }; }

function accountCheck(session, ev) {
  if (!MONEY_IN.has(ev.type) && !MONEY_OUT.has(ev.type)) return null;
  if (!session.accounts.has(ev.account_id)) return err(400, 'UNKNOWN_ACCOUNT');
  if (ev.type === 'TRANSFER' && ev.rail === 'INTERNAL' && !session.accounts.has(ev.counterparty.account_id)) {
    return err(400, 'UNKNOWN_ACCOUNT');
  }
  return null;
}

function store(session, seq, hash, res) {
  session.responses.set(seq, { status: res.status, body: res.body, hash });
}

// Best-effort answer when processing an event threw unexpectedly.
function safeFallback(session, ev) {
  if (!MONEY_IN.has(ev.type) && !MONEY_OUT.has(ev.type)) {
    return { status: 200, body: { decision: 'ACK', reason_codes: ['NONE'], matched_rules: [], actions: [] } };
  }
  const acct = session.accounts.get(ev.account_id);
  return {
    status: 200,
    body: {
      decision: MONEY_IN.has(ev.type) ? 'APPROVE' : session.defaultOutcome.decision,
      reason_codes: [MONEY_IN.has(ev.type) ? 'NONE' : session.defaultOutcome.reason],
      matched_rules: [], actions: [], balance_after: acct ? acct.balance : null, facts: {},
      explanation: 'Internal error while evaluating this event; answered with the ruleset default.',
    },
  };
}

// Process the next expected event(s) while they are available.
function drain(session) {
  while (session.pending.has(session.next)) {
    const p = session.pending.get(session.next);
    session.pending.delete(session.next);
    let res;
    try {
      res = processEvent(session, p.ev);
    } catch (e) {
      // Never let one event stall the night: answer it, keep its seq's turn, move on.
      console.error(`processEvent failed (session ${session.id}, seq ${p.ev.seq})`, e);
      res = safeFallback(session, p.ev);
    }
    store(session, p.ev.seq, p.hash, res);
    session.next += 1;
    for (const w of p.waiters) w(res);
  }
  armTimer(session);
}

// While a later event waits for a missing seq, give the missing seq up after gap_timeout_ms.
function armTimer(session) {
  if (session.pending.size === 0) {
    if (session.timer) { clearTimeout(session.timer); session.timer = null; }
    return;
  }
  if (session.timer && session.timer.forSeq === session.next) return;
  if (session.timer) clearTimeout(session.timer);
  const forSeq = session.next;
  const timer = setTimeout(() => {
    session.timer = null;
    if (session.next === forSeq && !session.pending.has(forSeq) && session.pending.size > 0) {
      // Give up the whole gap at once: every missing seq below the lowest waiting one.
      let lowest = Infinity;
      for (const s of session.pending.keys()) if (s < lowest) lowest = s;
      session.next = lowest;
    }
    drain(session);
  }, session.gapMs);
  timer.forSeq = forSeq;
  session.timer = timer;
}

// Returns a Promise of { status, body }.
function handleEvent(ev) {
  const invalid = validateEvent(ev);
  if (invalid) return Promise.resolve(err(invalid.status, invalid.error));

  let session = sessions.get(ev.session_id);
  const hash = hashOf(ev);

  if (!session) {
    if (ev.type !== 'SESSION_START') return Promise.resolve(err(400, 'UNKNOWN_SESSION'));
    session = newSession(ev);
    sessions.set(ev.session_id, session);
  }
  session.lastSeen = Date.now();

  // Duplicates and payload mismatches.
  const done = session.responses.get(ev.seq);
  if (done) {
    return Promise.resolve(done.hash === hash ? { status: done.status, body: done.body } : err(409, 'PAYLOAD_MISMATCH'));
  }
  const waiting = session.pending.get(ev.seq);
  if (waiting) {
    if (waiting.hash !== hash) return Promise.resolve(err(409, 'PAYLOAD_MISMATCH'));
    return new Promise((resolve) => waiting.waiters.push(resolve));
  }

  const bad = accountCheck(session, ev);
  if (bad) return Promise.resolve(bad);

  if (ev.seq < session.next) return Promise.resolve(err(409, 'STALE_SEQ'));

  return new Promise((resolve) => {
    session.pending.set(ev.seq, { ev, hash, waiters: [resolve] });
    drain(session);
  });
}

// Forget nights that have been idle for a long time.
setInterval(() => {
  const now = Date.now();
  for (const [id, s] of sessions) {
    if (now - s.lastSeen > SESSION_IDLE_MS && s.pending.size === 0) sessions.delete(id);
  }
}, 10 * 60 * 1000).unref();

function resetAll() { sessions.clear(); }

module.exports = { handleEvent, resetAll, hashOf };
