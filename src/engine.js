'use strict';
// Bank mechanics (Problem Statement §10): ledger, decision pipeline, holds, verdicts, freezes.

const { parseTs, parseDate, MONEY_IN, MONEY_OUT } = require('./validate');
const { factValue, isTableKeyword, keyOf, dhakaDay, dhakaHour } = require('./features');
const { evaluate, collectFacts } = require('./conditions');
const { compileRuleset } = require('./compiler');

const ACK = () => ({ decision: 'ACK', reason_codes: ['NONE'], matched_rules: [], actions: [] });
const SEVERITY = { APPROVE: 0, HOLD: 1, DECLINE: 2 };

function newSession(ev) {
  const cfg = ev.config;
  const accounts = new Map();
  for (const a of cfg.accounts) accounts.set(a.account_id, { balance: a.balance, customer: a.customer_id });
  return {
    id: ev.session_id,
    gapMs: cfg.gap_timeout_ms,
    holdCap: cfg.hold_capacity_per_hour,
    accounts,
    frozen: new Set(),
    ruleset: null, // compiled ruleset; null => no rules, default only
    defaultOutcome: defaultOf(cfg.rules),
    history: [], // processed events in seq order
    holds: new Map(), // seq -> { account, amount, internalTo, open }
    holdsPerHour: new Map(),
    fraudPayees: new Set(),
    // ordering / idempotency
    next: 1,
    responses: new Map(), // seq -> { status, body, hash }
    pending: new Map(), // seq -> { ev, hash, waiters: [] }
    givenUp: new Set(),
    timer: null,
    lastSeen: Date.now(),
  };
}

function defaultOf(rules) {
  const d = rules && rules.default;
  return {
    decision: d && typeof d.decision === 'string' ? d.decision : 'APPROVE',
    reason: d && typeof d.reason === 'string' ? d.reason : 'NONE',
  };
}

function installRules(session, raw) {
  session.defaultOutcome = defaultOf(raw);
  try {
    session.ruleset = compileRuleset(raw);
    return true;
  } catch (err) {
    if (process.env.DEBUG) console.error('compile failed', err);
    return false;
  }
}

// Processes one valid, new event in seq order. Returns { status, body }.
function processEvent(session, ev) {
  const t = parseTs(ev.ts);
  let result;
  switch (ev.type) {
    case 'SESSION_START': {
      const ok = installRules(session, ev.config.rules);
      if (!ok) session.ruleset = null;
      result = ok ? { status: 200, body: ACK() } : { status: 422, body: { error: 'COMPILATION_FAILED' } };
      break;
    }
    case 'RULES_UPDATE': {
      const prevDefault = session.defaultOutcome;
      const ok = installRules(session, ev.rules);
      if (!ok) session.defaultOutcome = prevDefault; // previous ruleset stays in force
      result = ok ? { status: 200, body: ACK() } : { status: 422, body: { error: 'COMPILATION_FAILED' } };
      break;
    }
    case 'ANALYST_VERDICT':
      applyVerdict(session, ev);
      result = { status: 200, body: ACK() };
      break;
    default:
      if (MONEY_IN.has(ev.type)) result = { status: 200, body: moneyIn(session, ev) };
      else if (MONEY_OUT.has(ev.type)) result = { status: 200, body: moneyOut(session, ev, t) };
      else result = { status: 200, body: ACK() };
  }
  session.history.push({ seq: ev.seq, type: ev.type, t, ev });
  return result;
}

function moneyIn(session, ev) {
  const acct = session.accounts.get(ev.account_id);
  acct.balance += ev.amount;
  return {
    decision: 'APPROVE', reason_codes: ['NONE'], matched_rules: [], actions: [],
    balance_after: acct.balance,
    explanation: `APPROVE: ${ev.type} of ${ev.amount} Taka credited to ${ev.account_id}; money coming in is always credited, no rules evaluated.`,
  };
}

function moneyOut(session, ev, t) {
  const acct = session.accounts.get(ev.account_id);
  const before = acct.balance;

  // Step 2: frozen account.
  if (session.frozen.has(ev.account_id)) {
    return {
      decision: 'DECLINE', reason_codes: ['ACCOUNT_FROZEN'], matched_rules: [], actions: [],
      balance_after: before,
      explanation: `DECLINE: account ${ev.account_id} is frozen; no rules evaluated.`,
    };
  }
  // Step 3: funds.
  if (before < ev.amount) {
    return {
      decision: 'DECLINE', reason_codes: ['INSUFFICIENT_FUNDS'], matched_rules: [], actions: [],
      balance_after: before,
      explanation: `DECLINE: available balance ${before} is lower than the amount ${ev.amount}; no rules evaluated.`,
    };
  }

  // Step 4: rule engine.
  const ctx = { session, ev, t, type: ev.type, history: session.history, balanceBefore: before, parseDate };
  const cache = new Map();
  const getFact = (name) => {
    if (!cache.has(name)) cache.set(name, factValue(name, ctx));
    return cache.get(name);
  };

  const rules = session.ruleset ? session.ruleset.rules.filter((r) => r.enabled) : [];
  const matched = [];
  for (const r of rules) {
    if (evaluate(r.when, getFact)) {
      matched.push(r);
      if (r.stop) break;
    }
  }

  let decision;
  let reasons;
  if (matched.length === 0) {
    decision = session.defaultOutcome.decision;
    reasons = [session.defaultOutcome.reason];
  } else {
    decision = matched.reduce((d, r) => (SEVERITY[r.then.decision] > SEVERITY[d] ? r.then.decision : d), 'APPROVE');
    reasons = [];
    for (const r of matched) {
      if (r.then.reason !== 'NONE' && !reasons.includes(r.then.reason)) reasons.push(r.then.reason);
    }
    if (reasons.length === 0) reasons = ['NONE'];
  }
  if (!(decision in SEVERITY)) decision = 'APPROVE';

  // Facts read by every enabled rule of the live ruleset.
  const facts = {};
  for (const r of rules) {
    for (const f of collectFacts(r.when, [])) {
      if (isTableKeyword(f) && !(f in facts)) facts[f] = getFact(f);
    }
  }

  // Step 5: hold capacity (per Dhaka clock hour of the event).
  const hourKey = `${dhakaDay(t)}:${dhakaHour(t)}`;
  if (decision === 'HOLD') {
    const used = session.holdsPerHour.get(hourKey) || 0;
    if (used >= session.holdCap) {
      decision = 'APPROVE';
      reasons = ['HOLD_CAPACITY_EXCEEDED'];
    } else {
      session.holdsPerHour.set(hourKey, used + 1);
    }
  }

  // Step 6: freeze.
  const actions = [];
  if (decision === 'DECLINE' && matched.some((r) => r.then.decision === 'DECLINE' && r.then.freeze)) {
    actions.push({ type: 'FREEZE', account_id: ev.account_id });
    session.frozen.add(ev.account_id);
  }

  // Step 7: apply the money effect.
  const internalTo = ev.type === 'TRANSFER' && ev.rail === 'INTERNAL' ? ev.counterparty.account_id : null;
  if (decision === 'APPROVE') {
    acct.balance -= ev.amount;
    if (internalTo && session.accounts.has(internalTo)) session.accounts.get(internalTo).balance += ev.amount;
  } else if (decision === 'HOLD') {
    acct.balance -= ev.amount;
    session.holds.set(ev.seq, { account: ev.account_id, amount: ev.amount, internalTo, open: true });
  }

  const ids = matched.map((r) => r.id);
  const factStr = Object.entries(facts).map(([k, v]) => `${k}=${JSON.stringify(v)}`).join(', ');
  const by = ids.length ? `by ${ids.join(', ')}` : 'by default (no rule matched)';
  let explanation = `${decision} ${by} (${reasons.join(', ')})`;
  if (factStr) explanation += `; facts: ${factStr}`;
  if (actions.length) explanation += `; account ${ev.account_id} frozen`;
  explanation += '.';

  return {
    decision, reason_codes: reasons, matched_rules: ids, actions,
    balance_after: acct.balance, facts, explanation,
  };
}

function applyVerdict(session, ev) {
  const ref = session.history.find((h) => h.seq === ev.ref_seq);
  const hold = session.holds.get(ev.ref_seq);
  if (hold && hold.open) {
    hold.open = false;
    if (ev.verdict === 'FRAUD') {
      session.accounts.get(hold.account).balance += hold.amount; // released
    } else if (hold.internalTo && session.accounts.has(hold.internalTo)) {
      session.accounts.get(hold.internalTo).balance += hold.amount; // captured + credited
    }
  }
  if (ev.verdict === 'FRAUD' && ref && ref.type === 'TRANSFER') {
    session.fraudPayees.add(keyOf(ref.ev.counterparty.account_id));
  }
}

module.exports = { newSession, processEvent };
