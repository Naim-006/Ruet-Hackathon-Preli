'use strict';
// Condition evaluation (Rule Language §1.3, §1.4). Every condition is exactly true or false.

const jsonType = (v) => {
  if (v === null) return 'null';
  if (Array.isArray(v)) return 'array';
  return typeof v; // 'string' | 'number' | 'boolean' | 'object'
};
const isScalar = (v) => ['string', 'number', 'boolean'].includes(jsonType(v));
const sameTypeEq = (a, b) => isScalar(a) && jsonType(a) === jsonType(b) && a === b;
const norm = (s) => s.normalize('NFC').toLowerCase();

function leaf(op, fact, value) {
  const missing = fact === null || fact === undefined;
  if (op === 'is_missing') return missing;
  if (missing) return false;
  switch (op) {
    case 'eq':
      return isScalar(fact) && jsonType(fact) === jsonType(value) && fact === value;
    case 'neq':
      return isScalar(fact) && jsonType(fact) === jsonType(value) && fact !== value;
    case 'gt': case 'gte': case 'lt': case 'lte':
      if (typeof fact !== 'number' || typeof value !== 'number') return false;
      if (op === 'gt') return fact > value;
      if (op === 'gte') return fact >= value;
      if (op === 'lt') return fact < value;
      return fact <= value;
    case 'in':
      return Array.isArray(value) && value.some((x) => sameTypeEq(fact, x));
    case 'not_in':
      return Array.isArray(value) && isScalar(fact) && !value.some((x) => sameTypeEq(fact, x));
    case 'contains_any': {
      if (typeof fact !== 'string' || !Array.isArray(value)) return false;
      const f = norm(fact);
      return value.some((x) => typeof x === 'string' && f.includes(norm(x)));
    }
    default:
      return false;
  }
}

// getFact(name) -> value or null
function evaluate(cond, getFact) {
  if (!cond || typeof cond !== 'object') return false;
  if (Array.isArray(cond.all)) return cond.all.every((c) => evaluate(c, getFact));
  if (Array.isArray(cond.any)) return cond.any.some((c) => evaluate(c, getFact));
  if (cond.not !== undefined) return !evaluate(cond.not, getFact);
  if (typeof cond.fact === 'string') return leaf(cond.op, getFact(cond.fact), cond.value);
  return false;
}

function collectFacts(cond, out) {
  if (!cond || typeof cond !== 'object') return out;
  if (Array.isArray(cond.all)) cond.all.forEach((c) => collectFacts(c, out));
  else if (Array.isArray(cond.any)) cond.any.forEach((c) => collectFacts(c, out));
  else if (cond.not !== undefined) collectFacts(cond.not, out);
  else if (typeof cond.fact === 'string' && !out.includes(cond.fact)) out.push(cond.fact);
  return out;
}

module.exports = { evaluate, collectFacts, leaf };
