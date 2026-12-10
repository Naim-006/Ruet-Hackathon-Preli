'use strict';
// Request validation (Problem Statement §7, §8.4).
// Returns null when the event is valid, otherwise { status, error }.

const EVENT_TYPES = new Set([
  'ANALYST_VERDICT', 'BENEFICIARY_ADD', 'BILL_PAY', 'CARD_TXN', 'DEVICE_CHANGE',
  'LOGIN', 'MFS_CASHOUT', 'PASSWORD_RESET', 'REMITTANCE_IN', 'RULES_UPDATE',
  'SALARY_CREDIT', 'SESSION_END', 'SESSION_START', 'SIM_SWAP', 'TRANSFER',
]);
const MONEY_IN = new Set(['SALARY_CREDIT', 'REMITTANCE_IN']);
const MONEY_OUT = new Set(['TRANSFER', 'MFS_CASHOUT', 'CARD_TXN', 'BILL_PAY']);

const RAILS = new Set(['NPSB', 'BEFTN', 'RTGS', 'INTERNAL']);
const ENTRY_MODES = new Set(['ONLINE', 'POS']);
const VERDICTS = new Set(['FRAUD', 'LEGIT']);
const SEGMENTS = new Set(['STUDENT', 'SALARIED', 'BUSINESS', 'ELDERLY', 'EXPAT_FAMILY', 'GENERAL']);
const AGE_BANDS = new Set(['18-25', '26-35', '36-45', '46-59', '60+']);

const TS_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})\+06:00$/;
const DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/;

function validDate(y, m, d) {
  if (m < 1 || m > 12 || d < 1) return false;
  const dim = new Date(Date.UTC(y, m, 0)).getUTCDate();
  return d <= dim;
}

// Parses a Dhaka timestamp into epoch seconds; returns null if malformed.
function parseTs(s) {
  if (typeof s !== 'string') return null;
  const m = TS_RE.exec(s);
  if (!m) return null;
  const [y, mo, d, h, mi, se] = m.slice(1).map(Number);
  if (!validDate(y, mo, d) || h > 23 || mi > 59 || se > 59) return null;
  return Date.UTC(y, mo - 1, d, h, mi, se) / 1000 - 6 * 3600;
}

// Parses YYYY-MM-DD into a day number (days since epoch); null if malformed.
function parseDate(s) {
  if (typeof s !== 'string') return null;
  const m = DATE_RE.exec(s);
  if (!m) return null;
  const [y, mo, d] = m.slice(1).map(Number);
  if (!validDate(y, mo, d)) return null;
  return Date.UTC(y, mo - 1, d) / 86400000;
}

class VErr extends Error {
  constructor(code) { super(code); this.code = code; }
}

const isObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
const isInt = (v) => typeof v === 'number' && Number.isInteger(v);

function need(obj, key) {
  if (!(key in obj) || obj[key] === null || obj[key] === undefined) throw new VErr('MISSING_FIELD');
  return obj[key];
}
function str(obj, key) {
  const v = need(obj, key);
  if (typeof v !== 'string') throw new VErr('INVALID_FIELD');
  return v;
}
function int(obj, key, min) {
  const v = need(obj, key);
  if (!isInt(v)) throw new VErr('INVALID_FIELD');
  if (min !== undefined && v < min) throw new VErr('INVALID_FIELD');
  return v;
}
function bool(obj, key) {
  const v = need(obj, key);
  if (typeof v !== 'boolean') throw new VErr('INVALID_FIELD');
  return v;
}
function obj(o, key) {
  const v = need(o, key);
  if (!isObj(v)) throw new VErr('INVALID_FIELD');
  return v;
}
function enm(o, key, set) {
  const v = str(o, key);
  if (!set.has(v)) throw new VErr('INVALID_FIELD');
  return v;
}
function ts(o, key) {
  const v = need(o, key);
  if (parseTs(v) === null) throw new VErr('INVALID_FIELD');
  return v;
}

function checkCustomer(e) {
  const c = obj(e, 'customer');
  str(c, 'id');
  enm(c, 'segment', SEGMENTS);
  enm(c, 'age_band', AGE_BANDS);
  int(c, 'account_age_days', 0);
  int(c, 'last_active_days', 0);
  int(c, 'avg_monthly_out', 0);
  str(c, 'home_geo');
}

function checkRuleset(r) {
  // Rulesets are always well-formed (Rule Language §1.1); only check the shape we rely on.
  if (!isObj(r)) throw new VErr('INVALID_FIELD');
  if (!Array.isArray(need(r, 'rules'))) throw new VErr('INVALID_FIELD');
}

function checkFields(e) {
  const t = e.type;
  switch (t) {
    case 'SESSION_START': {
      const c = obj(e, 'config');
      ts(c, 'night_start');
      ts(c, 'night_end');
      int(c, 'hold_capacity_per_hour', 0);
      int(c, 'gap_timeout_ms', 1);
      const accts = need(c, 'accounts');
      if (!Array.isArray(accts)) throw new VErr('INVALID_FIELD');
      for (const a of accts) {
        if (!isObj(a)) throw new VErr('INVALID_FIELD');
        str(a, 'account_id');
        str(a, 'customer_id');
        int(a, 'balance');
      }
      checkRuleset(need(c, 'rules'));
      return;
    }
    case 'RULES_UPDATE':
      checkRuleset(need(e, 'rules'));
      return;
    case 'SESSION_END':
      return;
    case 'ANALYST_VERDICT':
      int(e, 'ref_seq', 1);
      enm(e, 'verdict', VERDICTS);
      return;
    case 'LOGIN':
      checkCustomer(e); str(e, 'device_id'); str(e, 'geo'); bool(e, 'success');
      return;
    case 'SIM_SWAP':
      checkCustomer(e);
      return;
    case 'DEVICE_CHANGE':
      checkCustomer(e); str(e, 'old_device_id'); str(e, 'new_device_id');
      return;
    case 'PASSWORD_RESET':
      checkCustomer(e); str(e, 'device_id'); str(e, 'method');
      return;
    case 'BENEFICIARY_ADD': {
      checkCustomer(e);
      const b = obj(e, 'beneficiary');
      str(b, 'account_id'); str(b, 'bank'); str(b, 'name');
      return;
    }
    default:
      break;
  }
  // Money events.
  checkCustomer(e);
  str(e, 'account_id');
  int(e, 'amount', 1);
  switch (t) {
    case 'SALARY_CREDIT': str(e, 'source'); return;
    case 'REMITTANCE_IN': str(e, 'source_country'); return;
    case 'BILL_PAY': str(e, 'biller_category'); return;
    case 'CARD_TXN': {
      str(e, 'card_id');
      const m = obj(e, 'merchant');
      str(m, 'id'); str(m, 'category'); str(m, 'country');
      enm(e, 'entry_mode', ENTRY_MODES);
      return;
    }
    case 'MFS_CASHOUT':
      str(e, 'agent_id'); str(e, 'geo');
      if (e.memo !== undefined && e.memo !== null && typeof e.memo !== 'string') throw new VErr('INVALID_FIELD');
      return;
    case 'TRANSFER': {
      enm(e, 'rail', RAILS);
      str(e, 'device_id'); str(e, 'geo');
      const cp = obj(e, 'counterparty');
      str(cp, 'account_id'); str(cp, 'bank'); str(cp, 'name');
      if (!('first_seen' in cp)) throw new VErr('MISSING_FIELD');
      if (cp.first_seen !== null && parseDate(cp.first_seen) === null) throw new VErr('INVALID_FIELD');
      if (e.memo !== undefined && e.memo !== null && typeof e.memo !== 'string') throw new VErr('INVALID_FIELD');
      return;
    }
    default:
      return;
  }
}

// Stateless validation of the envelope and type-specific fields.
function validateEvent(e) {
  try {
    str(e, 'session_id');
    const seq = need(e, 'seq');
    if (!isInt(seq) || seq < 1) throw new VErr('INVALID_FIELD');
    const type = need(e, 'type');
    if (typeof type !== 'string') throw new VErr('INVALID_FIELD');
    if (!EVENT_TYPES.has(type)) return { status: 400, error: 'UNKNOWN_TYPE' };
    ts(e, 'ts');
    ts(e, 'received_at');
    checkFields(e);
    return null;
  } catch (err) {
    if (err instanceof VErr) return { status: 400, error: err.code };
    throw err;
  }
}

module.exports = {
  validateEvent, parseTs, parseDate, EVENT_TYPES, MONEY_IN, MONEY_OUT,
  RAILS, SEGMENTS, AGE_BANDS, ENTRY_MODES, VERDICTS,
};
