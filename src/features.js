'use strict';
// Features (Rule Language §1.6 and §2) and built-in facts (§1.5).
// Each feature is described by data so the rule parser can look it up by its meaning.

const OUT4 = ['TRANSFER', 'MFS_CASHOUT', 'CARD_TXN', 'BILL_PAY'];

// key: which field of the event the past event must share with the current one.
const KEY_PATH = {
  account: ['account_id'],
  customer: ['customer', 'id'],
  card: ['card_id'],
  device: ['device_id'],
  payee: ['counterparty', 'account_id'],
};

const amountGte10000 = (e) => typeof e.amount === 'number' && e.amount >= 10000;
const amountLte100 = (e) => typeof e.amount === 'number' && e.amount <= 100;
const loginFailed = (e) => e.success === false;
const loginOk = (e) => e.success === true;
const payeeNew = (e) => !e.counterparty || e.counterparty.first_seen === undefined || e.counterparty.first_seen === null;

// measure: count | distinct | sum | max | last | since
// field: the measured field path (distinct / sum / max / last)
// win: window in minutes (null: whole night); inc: current event counts too
// filter: { name, fn } extra condition on past events
// empty: value when nothing counts (0 or null = missing)
const FEATURES = {};
function def(name, spec) { FEATURES[name] = Object.assign({ name, inc: false, filter: null }, spec); }

def('f.agents_90m', { measure: 'distinct', field: ['agent_id'], kinds: ['MFS_CASHOUT'], key: 'account', win: 90, inc: true, empty: 0 });
def('f.bills_20m', { measure: 'count', kinds: ['BILL_PAY'], key: 'account', win: 20, empty: 0 });
def('f.card_30m', { measure: 'count', kinds: ['CARD_TXN'], key: 'card', win: 30, empty: 0 });
def('f.card_cnt_5m', { measure: 'count', kinds: ['CARD_TXN'], key: 'card', win: 5, empty: 0 });
def('f.card_count_10m', { measure: 'count', kinds: ['CARD_TXN'], key: 'card', win: 10, empty: 0 });
def('f.card_max_120m', { measure: 'max', field: ['amount'], kinds: ['CARD_TXN'], key: 'card', win: 120, inc: true, empty: null });
def('f.card_max_30m', { measure: 'max', field: ['amount'], kinds: ['CARD_TXN'], key: 'card', win: 30, empty: null });
def('f.card_txn_15m', { measure: 'count', kinds: ['CARD_TXN'], key: 'card', win: 15, empty: 0 });
def('f.cash_count_60m', { measure: 'count', kinds: ['MFS_CASHOUT'], key: 'customer', win: 60, empty: 0 });
def('f.cash_max_45m', { measure: 'max', field: ['amount'], kinds: ['MFS_CASHOUT'], key: 'account', win: 45, empty: null });
def('f.cashouts_10m', { measure: 'count', kinds: ['MFS_CASHOUT'], key: 'account', win: 10, empty: 0 });
def('f.cp_senders_30m', { measure: 'distinct', field: ['account_id'], kinds: ['TRANSFER'], key: 'payee', win: 30, inc: true, empty: 0 });
def('f.cust_amt_60m', { measure: 'sum', field: ['amount'], kinds: ['TRANSFER', 'LOGIN'], key: 'customer', win: 60, empty: 0 });
def('f.dev_big_60m', { measure: 'count', kinds: ['TRANSFER', 'MFS_CASHOUT'], key: 'device', win: 60, filter: { name: 'big', fn: amountGte10000 }, empty: 0 });
def('f.dev_fail_30m', { measure: 'count', kinds: ['LOGIN'], key: 'device', win: 30, filter: { name: 'failed', fn: loginFailed }, empty: 0 });
def('f.dev_people_60m', { measure: 'distinct', field: ['customer', 'id'], kinds: ['LOGIN', 'TRANSFER'], key: 'device', win: 60, empty: 0 });
def('f.devices_60m', { measure: 'distinct', field: ['device_id'], kinds: ['LOGIN'], key: 'customer', win: 60, empty: 0 });
def('f.failed_25m', { measure: 'count', kinds: ['LOGIN'], key: 'customer', win: 25, filter: { name: 'failed', fn: loginFailed }, empty: 0 });
for (const n of [20, 30, 45, 60]) {
  def(`f.failed_logins_${n}m`, { measure: 'count', kinds: ['LOGIN'], key: 'customer', win: n, filter: { name: 'failed', fn: loginFailed }, empty: 0 });
}
def('f.last_memo', { measure: 'last', field: ['memo'], kinds: ['TRANSFER'], key: 'account', win: null, empty: null });
def('f.last_out_memo', { measure: 'last', field: ['memo'], kinds: ['TRANSFER', 'MFS_CASHOUT'], key: 'account', win: null, empty: null });
def('f.last_reset_method', { measure: 'last', field: ['method'], kinds: ['PASSWORD_RESET'], key: 'customer', win: null, empty: null });
def('f.mins_since_device_change', { measure: 'since', kinds: ['DEVICE_CHANGE'], key: 'customer', win: null, empty: null });
def('f.mins_since_fail', { measure: 'since', kinds: ['LOGIN'], key: 'customer', win: null, filter: { name: 'failed', fn: loginFailed }, empty: null });
def('f.mins_since_login', { measure: 'since', kinds: ['LOGIN'], key: 'customer', win: null, filter: { name: 'ok', fn: loginOk }, empty: null });
def('f.mins_since_out', { measure: 'since', kinds: OUT4, key: 'account', win: null, empty: null });
def('f.mins_since_reset', { measure: 'since', kinds: ['PASSWORD_RESET'], key: 'customer', win: null, empty: null });
def('f.mins_since_sim_swap', { measure: 'since', kinds: ['SIM_SWAP'], key: 'customer', win: null, empty: null });
def('f.new_device', { measure: 'last', field: ['new_device_id'], kinds: ['DEVICE_CHANGE'], key: 'customer', win: null, empty: null });
def('f.out_cnt_60m', { measure: 'count', kinds: OUT4, key: 'account', win: 60, empty: 0 });
for (const n of [10, 15, 20, 25, 30]) {
  def(`f.out_count_${n}m`, { measure: 'count', kinds: OUT4, key: 'account', win: n, empty: 0 });
}
def('f.out_new_sum_90m', { measure: 'sum', field: ['amount'], kinds: ['TRANSFER'], key: 'account', win: 90, filter: { name: 'newpayee', fn: payeeNew }, empty: 0 });
def('f.out_sum_30m_inc', { measure: 'sum', field: ['amount'], kinds: OUT4, key: 'account', win: 30, inc: true, empty: 0 });
for (const n of [15, 30, 60, 90]) {
  def(`f.out_sum_${n}m`, { measure: 'sum', field: ['amount'], kinds: OUT4, key: 'account', win: n, empty: 0 });
}
def('f.payers_60m', { measure: 'distinct', field: ['account_id'], kinds: ['TRANSFER'], key: 'payee', win: 60, empty: 0 });
def('f.senders_15m', { measure: 'distinct', field: ['account_id'], kinds: ['TRANSFER'], key: 'payee', win: 15, inc: true, empty: 0 });
def('f.senders_to_cp_60m', { measure: 'distinct', field: ['account_id'], kinds: ['TRANSFER'], key: 'payee', win: 60, inc: true, empty: 0 });
def('f.small_card_10m', { measure: 'count', kinds: ['CARD_TXN'], key: 'card', win: 10, filter: { name: 'small', fn: amountLte100 }, empty: 0 });
def('f.tr_max_60m', { measure: 'max', field: ['amount'], kinds: ['TRANSFER'], key: 'account', win: 60, empty: null });

const BUILTINS = new Set([
  'account.balance', 'txn.hour', 'txn.geo_is_home', 'txn.amount_pct_of_monthly_avg',
  'counterparty.is_new', 'counterparty.first_seen_days', 'counterparty.confirmed_fraud',
  'counterparty.mins_since_beneficiary_add',
]);

function getPath(obj, path) {
  let v = obj;
  for (const p of path) {
    if (v === null || typeof v !== 'object' || Array.isArray(v)) return undefined;
    v = v[p];
  }
  return v;
}
const present = (v) => v !== undefined && v !== null;
const keyOf = (v) => JSON.stringify(v); // values of different types differ

// history: array of { seq, type, t (epoch seconds), ev } in seq order, earlier events only.
// cur: { type, t, ev } for the current event.
function computeFeature(name, history, cur) {
  const f = FEATURES[name];
  if (!f) return null;
  const k = getPath(cur.ev, KEY_PATH[f.key]);
  if (!present(k)) return null;
  const kk = keyOf(k);
  const lo = f.win === null ? -Infinity : cur.t - f.win * 60;
  const kinds = new Set(f.kinds);
  const qualifies = (h) => kinds.has(h.type)
    && h.t >= lo && h.t <= cur.t
    && present(getPath(h.ev, KEY_PATH[f.key])) && keyOf(getPath(h.ev, KEY_PATH[f.key])) === kk
    && (!f.filter || f.filter.fn(h.ev));

  if (f.measure === 'last' || f.measure === 'since') {
    for (let i = history.length - 1; i >= 0; i--) {
      const h = history[i];
      if (!qualifies(h)) continue;
      if (f.measure === 'since') return Math.floor((cur.t - h.t) / 60);
      const v = getPath(h.ev, f.field);
      return present(v) ? v : null;
    }
    return null;
  }

  const items = history.filter(qualifies);
  if (f.inc && qualifies(cur)) items.push(cur);
  switch (f.measure) {
    case 'count':
      return items.length;
    case 'distinct': {
      const s = new Set();
      for (const h of items) {
        const v = getPath(h.ev, f.field);
        if (present(v)) s.add(keyOf(v));
      }
      return s.size;
    }
    case 'sum': {
      let s = 0;
      for (const h of items) {
        const v = getPath(h.ev, f.field);
        if (typeof v === 'number') s += v;
      }
      return s;
    }
    case 'max': {
      let m = null;
      for (const h of items) {
        const v = getPath(h.ev, f.field);
        if (typeof v === 'number' && (m === null || v > m)) m = v;
      }
      return m;
    }
    default:
      return null;
  }
}

// Dhaka calendar day number of an epoch-seconds instant.
const dhakaDay = (t) => Math.floor((t + 6 * 3600) / 86400);
const dhakaHour = (t) => Math.floor(((t + 6 * 3600) % 86400) / 3600);

// ctx: { session, ev, t, type, history, balanceBefore }
function computeBuiltin(name, ctx) {
  const { ev, type } = ctx;
  const isOut = ['TRANSFER', 'MFS_CASHOUT', 'CARD_TXN', 'BILL_PAY'].includes(type);
  const isTransfer = type === 'TRANSFER';
  switch (name) {
    case 'account.balance':
      return isOut ? ctx.balanceBefore : null;
    case 'txn.hour':
      return isOut ? dhakaHour(ctx.t) : null;
    case 'txn.geo_is_home':
      if (!isOut || typeof ev.geo !== 'string') return null;
      return ev.geo === getPath(ev, ['customer', 'home_geo']);
    case 'txn.amount_pct_of_monthly_avg': {
      if (!isOut) return null;
      const avg = getPath(ev, ['customer', 'avg_monthly_out']);
      const denom = Math.max(1, typeof avg === 'number' ? avg : 0);
      return Number((BigInt(ev.amount) * 100n) / BigInt(denom));
    }
    case 'counterparty.is_new':
      return isTransfer ? ev.counterparty.first_seen === null : null;
    case 'counterparty.first_seen_days': {
      if (!isTransfer || ev.counterparty.first_seen === null) return null;
      const d = ctx.parseDate(ev.counterparty.first_seen);
      return d === null ? null : dhakaDay(ctx.t) - d;
    }
    case 'counterparty.confirmed_fraud':
      return isTransfer ? ctx.session.fraudPayees.has(keyOf(ev.counterparty.account_id)) : null;
    case 'counterparty.mins_since_beneficiary_add': {
      if (!isTransfer) return null;
      const cust = keyOf(getPath(ev, ['customer', 'id']));
      const payee = keyOf(ev.counterparty.account_id);
      for (let i = ctx.history.length - 1; i >= 0; i--) {
        const h = ctx.history[i];
        if (h.type !== 'BENEFICIARY_ADD') continue;
        if (keyOf(getPath(h.ev, ['customer', 'id'])) !== cust) continue;
        if (keyOf(getPath(h.ev, ['beneficiary', 'account_id'])) !== payee) continue;
        return Math.floor((ctx.t - h.t) / 60);
      }
      return null;
    }
    default:
      return null;
  }
}

// Value of any fact keyword for the current event; null means missing.
function factValue(name, ctx) {
  if (name.startsWith('event.')) {
    const v = getPath(ctx.ev, name.slice(6).split('.'));
    return v === undefined ? null : v;
  }
  if (BUILTINS.has(name)) return computeBuiltin(name, ctx);
  if (FEATURES[name]) return computeFeature(name, ctx.history, { type: ctx.type, t: ctx.t, ev: ctx.ev });
  return null;
}

const isTableKeyword = (name) => BUILTINS.has(name) || Object.prototype.hasOwnProperty.call(FEATURES, name);

module.exports = { FEATURES, BUILTINS, OUT4, factValue, isTableKeyword, getPath, dhakaHour, dhakaDay, keyOf };
