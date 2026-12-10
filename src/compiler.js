'use strict';
// Compiles the desk's spoken English rules into exact rules (Rule Language §1, §1.7, §2).
//
// Pipeline for one rule text:
//   1. normalise and replace quoted strings by placeholders (their content is kept verbatim);
//   2. read the outcome (decision, reason, freeze, stop) and cut it out of the text;
//   3. mask multi-word constructs that contain "and"/"or"/"," (comparisons, kind lists, value lists);
//   4. parse the grouping skeleton (both/either/all of these/N things/it is not the case that);
//   5. map each leaf to {fact, op, value} by its meaning, using the keyword table.
// Anything the keyword table does not define becomes an unknown fact, which always reads as missing.

const { FEATURES } = require('./features');

const UNKNOWN = '__undefined__';

const REASONS = [
  ['account takeover', 'ACCOUNT_TAKEOVER'],
  ['mule activity', 'MULE_ACTIVITY'],
  ['social engineering scam', 'SOCIAL_ENGINEERING_SCAM'],
  ['card testing', 'CARD_TESTING'],
  ['dormant reactivation', 'DORMANT_REACTIVATION'],
];

const NUMWORDS = { two: 2, three: 3, four: 4, five: 5, six: 6, seven: 7, both: 2 };

// ---------------------------------------------------------------- step 1
function prepare(text) {
  let s = String(text)
    .replace(/[“”„‟″«»]/g, '"')
    .replace(/[‘’‚‛′]/g, "'")
    .replace(/[–—]/g, '-')
    .replace(/ /g, ' ');
  const quotes = [];
  s = s.replace(/"([^"]*)"/g, (_, q) => { quotes.push(q); return ` ⟦q${quotes.length - 1}⟧ `; });
  s = s.toLowerCase().replace(/\s+/g, ' ').trim();
  return { s, quotes };
}

// ---------------------------------------------------------------- step 2
function extractOutcome(s) {
  const decisions = [...s.matchAll(/\b(approve|hold|decline)\b/g)].map((m) => m[1]);
  const uniq = [...new Set(decisions)];
  if (uniq.length === 0) throw new Error('no decision');
  let decision = uniq[0];
  if (uniq.length > 1) {
    // Prefer the verb that is directly followed by an object/reason ("decline it as ...").
    const m = /\b(approve|hold|decline)\s+(?:it|this|that|the\s+\w+)\b/.exec(s);
    if (m) decision = m[1];
  }
  let reason = null;
  for (const [phrase, code] of REASONS) if (s.includes(phrase)) { reason = code; break; }
  if (!reason && /no fraud reason/.test(s)) reason = 'NONE';
  if (!reason) reason = 'NONE';
  const freeze = /\bfreez(e|es|ing)\s+(the|their|this|that|its|his|her)\s+account\b/.test(s);
  let stop;
  if (/\b(do\s*n[o']?t|do not|never)\s+check\s+any\s+(further|more|other)\s+rules?\b/.test(s)) stop = true;
  else if (/\bkeep\s+checking\b/.test(s)) stop = false;
  else stop = false;

  const X = ' ⟦x⟧ ';
  let c = s;
  c = c.replace(/\b(?:and\s+|then\s+|also\s+|,\s*)*(?:do\s*n[o']?t|do not|never)\s+check\s+any\s+(?:further|more|other)\s+rules?(?:\s+after\s+(?:this|that)(?:\s+one)?)?\b/g, X);
  c = c.replace(/\b(?:and\s+|then\s+|,\s*)*keep\s+checking\s+(?:the\s+rest|the\s+other\s+rules|the\s+remaining\s+rules|further|on)(?:\s+of\s+the\s+rules)?(?:\s+afterwards?)?\b/g, X);
  c = c.replace(/\b(?:and\s+|also\s+|then\s+)*freez(?:e|es|ing)\s+(?:the|their|this|that|its|his|her)\s+account\b/g, X);
  c = c.replace(/\b(?:then\s+|you\s+should\s+|we\s+should\s+|should\s+|must\s+|please\s+)?(?:approve|hold|decline)\b(?:\s+(?:it|this(?:\s+one)?|that(?:\s+one)?|them|the\s+(?:payment|transaction|transfer|event|request|cash-?out|card\s+payment|bill\s+payment|money\s+movement|outgoing\s+payment)))?(?:\s+for\s+(?:the\s+)?(?:analysts?|review|analyst\s+review)(?:\s+to\s+(?:review|check|look\s+at))?)?/g, X);
  c = c.replace(/\b(?:as|for|citing|under|with\s+reason|reason|labelled|labeled|marked)?\s*(?:an?\s+|the\s+)?(?:likely\s+|suspected\s+|possible\s+|probable\s+)?(?:account takeover|mule activity|social engineering scam|card testing|dormant reactivation)\b(?:\s+case)?/g, X);
  c = c.replace(/\b(?:with\s+|and\s+)?(?:give\s+|giving\s+)?no fraud reason\b/g, X);
  c = c.replace(/\b(?:once|if|when|after|whenever|as\s+soon\s+as)\s+(?:that|this|it|the\s+rule|this\s+rule|all\s+of\s+that|all\s+that)\s+(?:matches|has\s+matched|is\s+matched|applies|fires|happens|holds)\b/g, X);
  c = c.replace(/\bin\s+(?:that|this|such\s+a)\s+case\b/g, X);
  c = c.replace(/\bafter\s+(?:that|this)\b/g, X);

  // The condition is what remains around the outcome markers.
  const parts = c.split('⟦x⟧').map(cleanEdges).filter((p) => /[a-z0-9⟦]/.test(p));
  let cond;
  if (parts.length === 0) cond = '';
  else if (parts.length === 1) cond = parts[0];
  else cond = parts.join(', and ');
  return { decision: decision.toUpperCase(), reason, freeze: decision === 'decline' && freeze, stop, cond };
}

const EDGE_WORDS = /^(?:and|then|also|so|but|,|\.|;|:|-|if|when|whenever|where|once|provided(?:\s+that)?|as\s+long\s+as|in\s+case|should|only)\b\s*/;
function cleanEdges(p) {
  let s = p.trim();
  for (let i = 0; i < 20; i++) {
    const before = s;
    s = s.replace(/^[\s,.;:!-]+/, '').replace(/[\s,.;:!-]+$/, '');
    s = s.replace(EDGE_WORDS, '');
    s = s.replace(/\s+(?:and|then|also|so|,|if|when)$/, '');
    s = s.trim();
    if (s === before) break;
  }
  return s;
}

// ---------------------------------------------------------------- step 3
const KIND_WORD = String.raw`(?:(?:made|making|sent|sending|did|doing|paid|paying)\s+(?:an?\s+|any\s+)?)?(?:outgoing\s+)?(?:transfers?|mfs\s+cash-?\s?outs?|cash-?\s?outs?|card\s+payments?|bill\s+payments?|logins?|log-?ins?|logged\s+in|logging\s+in|sim\s+swaps?|device\s+changes?|password\s+resets?)`;
const KIND_SEP = String.raw`(?:\s*,\s*(?:or|and)\s+|\s*,\s*|\s+or\s+|\s+and\s+)`;
const KIND_LIST_RE = new RegExp(String.raw`\(?\s*(?:an?\s+)?${KIND_WORD}(?:${KIND_SEP}(?:an?\s+)?${KIND_WORD})+\s*\)?`, 'g');

function kindsIn(text) {
  const k = new Set();
  if (/\btransfer|\btransferred\b/.test(text)) k.add('TRANSFER');
  if (/\bmfs\b|cash-?\s?outs?\b|cashed\s+out|\bcash\s+out/.test(text)) k.add('MFS_CASHOUT');
  if (/card\s+payments?|card\s+transactions?|card\s+charges?|charges?\s+on\s+(?:the|this)\s+card|paid\s+by\s+card|card\s+was\s+used|uses?\s+of\s+(?:the|this)\s+card/.test(text)) k.add('CARD_TXN');
  if (/bill\s+payments?|\bbills?\b|paid\s+a\s+bill/.test(text)) k.add('BILL_PAY');
  if (/\blog-?ins?\b|\blog\s+in\b|logged\s+in|logging\s+in|sign(?:ed)?\s+in/.test(text)) k.add('LOGIN');
  if (/sim\s+(?:card\s+)?(?:swap|was\s+swapped|swapped|replace|was\s+replaced|got\s+replaced)/.test(text)) k.add('SIM_SWAP');
  if (/device\s+changes?|changed\s+(?:their|the|his|her)\s+device|moved\s+(?:the\s+account\s+)?to\s+a\s+new\s+device|switched\s+(?:to\s+a\s+new\s+)?devices?/.test(text)) k.add('DEVICE_CHANGE');
  if (/password\s+(?:was\s+)?resets?|reset\s+(?:their|the|his|her)\s+password|password\s+was\s+reset/.test(text)) k.add('PASSWORD_RESET');
  return k;
}

const VALUE_ITEM = String.raw`(?:⟦q\d+⟧|⟦age:[^⟧]+⟧|the\s+number\s+-?\d+|the\s+string\s+⟦q\d+⟧|-?\d+|true|false|null|expat\s+famil(?:y|ies)|point\s+of\s+sale|mfs\s+cash-?\s?outs?|card\s+payments?|bill\s+payments?|sim\s+swaps?|device\s+changes?|password\s+resets?|beneficiary\s+adds?|salary\s+credits?|incoming\s+remittances?|analyst\s+verdicts?|[a-z_]+)`;
const ENUM_WORDS = new Set([
  'npsb', 'beftn', 'rtgs', 'internal', 'student', 'students', 'salaried', 'business', 'elderly', 'general',
  'expat_family', 'online', 'pos', 'fraud', 'legit', 'transfer', 'transfers', 'login', 'logins',
  'transfer', 'true', 'false', 'null',
]);

function isValueItem(raw) {
  if (/^[a-z_]+$/.test(raw)) return ENUM_WORDS.has(raw);
  return true;
}

function parseValueItem(raw, quotes) {
  let m;
  if ((m = /^⟦q(\d+)⟧$/.exec(raw))) return { t: 'str', v: quotes[Number(m[1])] };
  if ((m = /^the\s+string\s+⟦q(\d+)⟧$/.exec(raw))) return { t: 'str', v: quotes[Number(m[1])] };
  if ((m = /^the\s+number\s+(-?\d+)$/.exec(raw))) return { t: 'num', v: Number(m[1]) };
  if ((m = /^⟦age:([^⟧]+)⟧$/.exec(raw))) return { t: 'enum', v: m[1], word: m[1] };
  if (/^-?\d+$/.test(raw)) return { t: 'num', v: Number(raw) };
  if (raw === 'true') return { t: 'bool', v: true };
  if (raw === 'false') return { t: 'bool', v: false };
  if (raw === 'null') return { t: 'null', v: null };
  return { t: 'enum', word: raw };
}

function maskCondition(cond, quotes) {
  const lists = [];
  let s = ` ${cond} `;

  // Parentheticals that carry no meaning.
  s = s.replace(/\(\s*both\s+ends(?:\s+of\s+the\s+window)?\s+(?:are\s+)?included\s*\)/g, ' ');
  s = s.replace(/,?\s*both\s+ends(?:\s+of\s+the\s+window)?\s+(?:are\s+)?included\s*,?/g, ' ');

  // Empty lists / groups said as one.
  s = s.replace(/\ball\s+of\s+an\s+empty\s+list\s+of\s+conditions\s+(?:are|is)\s+(?:met|true)(?:\s*,?\s*which\s+is\s+always\s+true)?/g, ' ⟦true⟧ ');
  s = s.replace(/\b(?:any|at\s+least)\s+(?:one\s+)?of\s+an\s+empty\s+list\s+of\s+conditions\s+(?:are|is)\s+(?:met|true)(?:\s*,?\s*which\s+is\s+never\s+true)?/g, ' ⟦false⟧ ');
  s = s.replace(/\b(contains\s+any|is\s+one|is\s+none|is\s+not\s+one|one|none|any)\s+of\s+an\s+empty\s+list(?:\s+of\s+(?:values|strings|words|items|options|elements))?(?:\s*,?\s*which\s+is\s+(?:always|never)\s+(?:true|false))?/g, (_, w) => {
    const op = w.startsWith('contains') ? 'contains_any' : /none|not/.test(w) ? 'not_in' : 'in';
    lists.push({ op, items: [] });
    return ` ⟦list:${lists.length - 1}⟧ `;
  });

  // Age bands.
  // Only when it is really an age: "aged 60 or more", "60 or older", "60+", "18-25", "aged 26 to 35".
  s = s.replace(/\b(?:aged?\s+(?:between\s+)?|age\s+band\s+(?:of\s+|is\s+)?)(18|26|36|46)\s*(?:-|to|and)\s*(25|35|45|59)\b(?:\s+years?(?:\s+old)?)?/g, (_, a, b) => ` ⟦age:${a}-${b}⟧ `);
  s = s.replace(/(?<![\w:-])(18|26|36|46)-(25|35|45|59)(?![\w-])/g, (_, a, b) => ` ⟦age:${a}-${b}⟧ `);
  s = s.replace(/\b(?:aged?\s+|age\s+band\s+(?:of\s+|is\s+)?)60\s*(?:\+|or\s+(?:more|older|over|above))(?:\s+years?(?:\s+old)?)?/g, ' ⟦age:60+⟧ ');
  s = s.replace(/(?<![\w:-])60\s*(?:\+|or\s+older|years?\s+(?:old\s+)?or\s+(?:more|older))(?![\w])/g, ' ⟦age:60+⟧ ');

  // Value lists.
  const LIST_HEAD = /\b(contains\s+any|includes\s+any|has\s+any|is\s+not\s+one|is\s+none|is\s+one|are\s+none|are\s+one|was\s+one|was\s+none|none|one)\s+of(?:\s+(?:these|the\s+following))?(?:\s+(?:values|words|strings|places|cities|countries|categories|options))?(?:\s*,?\s*ignoring\s+case)?\s*:?\s*/g;
  let out = '';
  let last = 0;
  let m;
  while ((m = LIST_HEAD.exec(s))) {
    const head = m[1];
    const pre = s.slice(Math.max(0, m.index - 6), m.index);
    if (/^(one)$/.test(head) && /\bany\s+$/.test(pre)) continue; // "any one of these:" is a group
    const items = [];
    let pos = m.index + m[0].length;
    const itemRe = new RegExp(`^${VALUE_ITEM}`);
    const sepRe = new RegExp(`^${KIND_SEP}`);
    let im = itemRe.exec(s.slice(pos));
    if (!im || !isValueItem(im[0])) continue;
    items.push(im[0]);
    pos += im[0].length;
    for (;;) {
      const sm = sepRe.exec(s.slice(pos));
      if (!sm) break;
      const nm = itemRe.exec(s.slice(pos + sm[0].length));
      if (!nm || !isValueItem(nm[0])) break;
      // "... is one of "A" or "B", and the amount ..." stops before ", and the".
      items.push(nm[0]);
      pos += sm[0].length + nm[0].length;
    }
    const op = head.startsWith('contains') || head.startsWith('includes') || head.startsWith('has') ? 'contains_any'
      : /none|not/.test(head) ? 'not_in' : 'in';
    lists.push({ op, items: items.map((r) => parseValueItem(r, quotes)) });
    out += `${s.slice(last, m.index)} ⟦list:${lists.length - 1}⟧ `;
    last = pos;
    LIST_HEAD.lastIndex = pos;
  }
  s = out + s.slice(last);

  // Lists of event kinds ("transfers, MFS cash-outs, card payments or bill payments").
  s = s.replace(KIND_LIST_RE, (m) => {
    const k = [...kindsIn(m)].sort().join('+');
    return k ? ` ⟦kinds:${k}⟧ ` : m;
  });
  s = s.replace(/\bcity\s+or\s+district\b|\bdistrict\s+or\s+city\b/g, 'city');
  s = s.replace(/\bis\s+(?:missing\s+or\s+null|null\s+or\s+missing)\b|\bis\s+missing\b/g, ' ⟦missing⟧ ');

  // "counting this one" / "including this one" (the current event also counts).
  s = s.replace(/\s*,?\s*\(?\b(?:counting|including|includ(?:es|ing)|plus|together\s+with|as\s+well\s+as)\s+(?:this|the\s+current)\s+(?:one|event|payment|transaction|transfer|cash-?\s?out|card\s+payment|bill\s+payment)(?:\s+(?:too|itself|as\s+well))?\)?\s*,?/g, ' ⟦inc⟧ ');
  s = s.replace(/\s*,?\s*\(?\b(?:with\s+)?this\s+(?:one|event|payment|transaction)\s+(?:included|counted|counting|also\s+counts|counts\s+too|counts\s+as\s+well)\)?\s*,?/g, ' ⟦inc⟧ ');
  s = s.replace(/\s*,?\s*\(?\bnot\s+(?:counting|including)\s+(?:this|the\s+current)\s+(?:one|event|payment|transaction|transfer)\)?\s*,?/g, ' ');

  // Windows: "in the 10 minutes before this one".
  s = s.replace(/\b(?:in|during|over|within|across|from)?\s*the\s+(?:last\s+|past\s+|previous\s+|preceding\s+)?(\d+)\s+minutes?\b(?:\s+(?:before|prior\s+to|leading\s+up\s+to|up\s+to|ahead\s+of)\s+(?:this|the\s+current|the\s+present|now)(?:\s+(?:one|event|payment|transaction|transfer|cash-?\s?out|card\s+payment|bill\s+payment|request|moment))?)?/g,
    (_, n) => ` ⟦win:${n}⟧ `);
  s = s.replace(/\b(\d+)\s+minutes?\s+(?:before|prior\s+to|leading\s+up\s+to)\s+(?:this|the\s+current)(?:\s+(?:one|event|payment|transaction|transfer|cash-?\s?out|card\s+payment|bill\s+payment|request))?/g,
    (_, n) => ` ⟦win:${n}⟧ `);

  // Numeric comparisons.
  const U = String.raw`(?:\s+(?:taka|tk|bdt|minutes?|mins?|times?|days?|hours?|percent|per\s?cent|%|ago|different|distinct|separate|outgoing|payments?|transfers?|cash-?\s?outs?|logins?|failed|attempts?|accounts?|agents?|devices?|customers?|people|senders?|payers?|card|bill|mfs|of\s+them|in\s+total|altogether))*`;
  const num = String.raw`(?:the\s+number\s+)?(-?\d+)`;
  s = s.replace(new RegExp(String.raw`(?<![\w-])${num}(${U})\s*,?\s+or\s+(more|greater|higher|longer|above|over|older|less|fewer|lower|smaller|shorter|below|under)\b`, 'g'),
    (_, n, units, w) => ` ⟦cmp:${/more|greater|higher|longer|above|over|older/.test(w) ? 'gte' : 'lte'}:${n}⟧${units} `);
  s = s.replace(new RegExp(String.raw`\b(?:at\s+least|no\s+less\s+than|not\s+less\s+than|no\s+fewer\s+than|not\s+fewer\s+than|a\s+minimum\s+of|minimum\s+of)\s+${num}`, 'g'), (_, n) => ` ⟦cmp:gte:${n}⟧ `);
  s = s.replace(new RegExp(String.raw`\b(?:no\s+more\s+than|not\s+more\s+than|at\s+most|a\s+maximum\s+of|maximum\s+of|no\s+greater\s+than|not\s+greater\s+than)\s+${num}`, 'g'), (_, n) => ` ⟦cmp:lte:${n}⟧ `);
  s = s.replace(new RegExp(String.raw`\b(?:more\s+than|greater\s+than|higher\s+than|larger\s+than|bigger\s+than|over|above|exceeds|exceeding|in\s+excess\s+of)\s+${num}`, 'g'), (_, n) => ` ⟦cmp:gt:${n}⟧ `);
  s = s.replace(new RegExp(String.raw`\b(?:less\s+than|fewer\s+than|lower\s+than|smaller\s+than|under|below)\s+${num}`, 'g'), (_, n) => ` ⟦cmp:lt:${n}⟧ `);

  s = s.replace(/\s+/g, ' ').trim();
  return { s, lists };
}

// ---------------------------------------------------------------- step 4
function tokenize(s) {
  const toks = [];
  const re = /⟦[^⟧]*⟧|[a-z0-9_+%'.-]+|[,;:()]/g;
  let m;
  while ((m = re.exec(s))) {
    let t = m[0];
    if (t.length > 1 && t.endsWith('.') && !/^\d+\.\d+$/.test(t)) { toks.push(t.slice(0, -1)); toks.push('.'); continue; }
    toks.push(t);
  }
  return toks;
}

const FILLERS = [
  ['on', 'top', 'of', 'both', 'of', 'those'], ['on', 'top', 'of', 'both', 'of', 'these'],
  ['on', 'top', 'of', 'all', 'of', 'that'], ['on', 'top', 'of', 'all', 'that'], ['on', 'top', 'of', 'those'],
  ['on', 'top', 'of', 'that'], ['on', 'top', 'of', 'this'], ['on', 'top', 'of', 'these'],
  ['in', 'addition', 'to', 'that'], ['in', 'addition'], ['as', 'well', 'as'], ['additionally'], ['furthermore'],
  ['moreover'], ['besides', 'that'], ['and', 'also'], ['also'], ['plus'], ['that'], ['at', 'the', 'same', 'time'],
  ['on', 'the', 'condition', 'that'], ['provided', 'that'], ['if'], ['when'], ['whenever'], ['where'],
];
const NOT_HEADS = [
  ['it', 'is', 'not', 'the', 'case', 'that'], ["it's", 'not', 'the', 'case', 'that'],
  ['it', 'is', 'not', 'true', 'that'], ["it's", 'not', 'true', 'that'], ["it", "isn't", 'the', 'case', 'that'],
  ['it', 'is', 'not', 'so', 'that'],
];

class Parser {
  constructor(toks) { this.t = toks; this.i = 0; }
  peek(o = 0) { return this.t[this.i + o]; }
  at(words) { for (let k = 0; k < words.length; k++) if (this.t[this.i + k] !== words[k]) return false; return true; }
  eat(words) { if (this.at(words)) { this.i += words.length; return true; } return false; }
  done() { return this.i >= this.t.length; }

  skipFillers() {
    let moved = true;
    while (moved && !this.done()) {
      moved = false;
      for (const f of FILLERS) {
        // Do not swallow "that" when it starts a real leaf like "that account ...".
        if (f.length === 1 && f[0] === 'that' && this.peek(1) && /^(account|payee|card|device|customer)$/.test(this.peek(1))) continue;
        if (this.eat(f)) { moved = true; break; }
      }
    }
  }

  // Reads a separator: [,|;] [and|or|nor|but]. Returns 'and' | 'or' | 'nor' | ',' or null.
  separator() {
    const save = this.i;
    let comma = false;
    while (this.peek() === ',' || this.peek() === ';') { this.i++; comma = true; }
    const w = this.peek();
    if (w === 'and' || w === 'but' || w === 'while') { this.i++; return 'and'; }
    if (w === 'or') { this.i++; return 'or'; }
    if (w === 'nor') { this.i++; return 'nor'; }
    if (comma) return ',';
    this.i = save;
    return null;
  }

  groupHead() {
    // "three things come together:", "all of these:", "any one of these:", "both of these:"
    const save = this.i;
    const w = this.peek();
    let kind = null;
    let count = null;
    if (w in NUMWORDS || /^\d$/.test(w || '')) {
      const n = NUMWORDS[w] || Number(w);
      this.i++;
      this.eat(['of']);
      this.eat(['these']);
      this.eat(['the', 'following']);
      if (/^(things|conditions|checks|points|facts|signals)$/.test(this.peek() || '')) {
        this.i++;
        kind = 'all';
        count = n;
      }
    } else if (this.eat(['all', 'of', 'these']) || this.eat(['all', 'of', 'the', 'following']) || this.eat(['all', 'the', 'following']) || this.eat(['each', 'of', 'these'])) {
      kind = 'all';
      if (/^(two|three|four|five)$/.test(this.peek() || '')) { count = NUMWORDS[this.peek()]; this.i++; }
      if (/^(things|conditions|checks|points)$/.test(this.peek() || '')) this.i++;
    } else if (this.eat(['any', 'one', 'of', 'these']) || this.eat(['any', 'of', 'these']) || this.eat(['any', 'one', 'of', 'the', 'following'])
      || this.eat(['any', 'of', 'the', 'following']) || this.eat(['at', 'least', 'one', 'of', 'these']) || this.eat(['at', 'least', 'one', 'of', 'the', 'following'])
      || this.eat(['one', 'of', 'these']) || this.eat(['one', 'of', 'the', 'following'])) {
      kind = 'any';
      if (/^(two|three|four|five)$/.test(this.peek() || '')) { count = NUMWORDS[this.peek()]; this.i++; }
      if (/^(things|conditions|checks|points)$/.test(this.peek() || '')) this.i++;
    }
    if (!kind) { this.i = save; return null; }
    // Optional verb phrase up to the colon: "come together", "are true", "holds", "is met", ...
    const save2 = this.i;
    let k = 0;
    while (!this.done() && this.peek() !== ':' && k < 5) { this.i++; k++; }
    if (this.peek() === ':') this.i++;
    else this.i = save2;
    return { kind, count };
  }

  parseList(stopAtComma = false) {
    const items = [this.parseItem()];
    const conns = [];
    for (;;) {
      const save = this.i;
      const sep = this.separator();
      if (!sep || this.done() || this.peek() === '.' || this.peek() === ')') { this.i = save; break; }
      if (stopAtComma && sep === ',') { this.i = save; break; }
      items.push(this.parseItem());
      conns.push(sep);
    }
    while (this.peek() === '.' && this.i < this.t.length - 1) {
      // Another sentence that continues the condition.
      this.i++;
      if (this.done()) break;
      items.push(this.parseItem());
      conns.push('and');
    }
    if (items.length === 1) return items[0];
    const hasOr = conns.includes('or');
    const hasAnd = conns.includes('and');
    const op = hasOr && !hasAnd ? 'any' : hasAnd && !hasOr ? 'all' : (conns[conns.length - 1] === 'or' ? 'any' : 'all');
    return { [op]: items };
  }

  parseGroupItems(kind, count) {
    const items = [this.parseItem()];
    const want = kind === 'all' ? 'and' : 'or';
    let closed = false;
    for (;;) {
      if (count && items.length >= count) break;
      const save = this.i;
      const sep = this.separator();
      if (!sep || this.done() || this.peek() === '.') { this.i = save; break; }
      if (!count && closed) { this.i = save; break; }
      if (!count && sep !== ',' && sep !== want) { this.i = save; break; }
      items.push(this.parseItem());
      if (sep === want) closed = true;
    }
    return { [kind]: items };
  }

  parseItem() {
    this.skipFillers();
    for (const h of NOT_HEADS) {
      if (this.eat(h)) return { not: this.parseItem() };
    }
    if (this.peek() === '⟦true⟧') { this.i++; return { all: [] }; }
    if (this.peek() === '⟦false⟧') { this.i++; return { any: [] }; }
    if (this.peek() === '(') {
      this.i++;
      const inner = this.parseList();
      if (this.peek() === ')') this.i++;
      return inner;
    }
    if (this.peek() === 'neither') {
      this.i++;
      const a = this.parseItem();
      while (this.peek() === ',') this.i++;
      this.eat(['nor']);
      const b = this.parseItem();
      return { not: { any: [a, b] } };
    }
    if (this.peek() === 'either') {
      this.i++;
      const items = [this.parseItem()];
      for (;;) {
        const save = this.i;
        while (this.peek() === ',') this.i++;
        if (this.peek() !== 'or') { this.i = save; break; }
        this.i++;
        items.push(this.parseItem());
      }
      return { any: items };
    }
    if (this.peek() === 'both' && this.peek(1) !== 'of') {
      this.i++;
      const a = this.parseItem();
      while (this.peek() === ',') this.i++;
      this.eat(['and']);
      const b = this.parseItem();
      return { all: [a, b] };
    }
    const g = this.groupHead();
    if (g) return this.parseGroupItems(g.kind, g.count);
    // Leaf: everything up to the next separator.
    const start = this.i;
    while (!this.done()) {
      const w = this.peek();
      if (w === ',' || w === ';' || w === 'and' || w === 'or' || w === 'nor' || w === '.' || w === ')' || w === 'but') break;
      this.i++;
    }
    return { leaf: this.t.slice(start, this.i).join(' ') };
  }
}

// ---------------------------------------------------------------- step 5
const SEGMENT_WORDS = [
  [/\bexpat[\s_]famil(?:y|ies)\b/, 'EXPAT_FAMILY'], [/\bstudents?\b/, 'STUDENT'], [/\bsalaried\b/, 'SALARIED'],
  [/\bbusiness(?:es)?\b/, 'BUSINESS'], [/\belderly\b/, 'ELDERLY'], [/\bgeneral\b/, 'GENERAL'],
];
const TYPE_WORDS = [
  [/^mfs\s+cash-?\s?outs?$|^cash-?\s?outs?$/, 'MFS_CASHOUT'], [/^card\s+payments?$/, 'CARD_TXN'], [/^bill\s+payments?$/, 'BILL_PAY'],
  [/^transfers?$/, 'TRANSFER'], [/^logins?$/, 'LOGIN'], [/^sim\s+swaps?$/, 'SIM_SWAP'], [/^device\s+changes?$/, 'DEVICE_CHANGE'],
  [/^password\s+resets?$/, 'PASSWORD_RESET'], [/^beneficiary\s+adds?$/, 'BENEFICIARY_ADD'], [/^salary\s+credits?$/, 'SALARY_CREDIT'],
  [/^incoming\s+remittances?$/, 'REMITTANCE_IN'], [/^analyst\s+verdicts?$/, 'ANALYST_VERDICT'],
];

function enumValue(fact, word) {
  const w = word.toLowerCase();
  switch (fact) {
    case 'event.rail': return ['npsb', 'beftn', 'rtgs', 'internal'].includes(w) ? w.toUpperCase() : word;
    case 'event.entry_mode': return w === 'online' ? 'ONLINE' : (w === 'pos' || w === 'point of sale') ? 'POS' : word;
    case 'event.verdict': return w === 'fraud' ? 'FRAUD' : w === 'legit' ? 'LEGIT' : word;
    case 'event.customer.segment':
      for (const [re, v] of SEGMENT_WORDS) if (re.test(w)) return v;
      return word.toUpperCase();
    case 'event.customer.age_band': return word;
    case 'event.type':
      for (const [re, v] of TYPE_WORDS) if (re.test(w)) return v;
      return word.toUpperCase();
    default: return word;
  }
}

function toValue(fact, item) {
  if (item.t === 'enum') return enumValue(fact, item.word);
  return item.v;
}

// Feature lookup by its described dimensions.
function matchFeature(d) {
  const cands = Object.values(FEATURES).filter((f) => f.measure === d.measure && (f.win === d.win));
  if (cands.length === 0) return null;
  const sameKinds = (f) => f.kinds.length === d.kinds.size && f.kinds.every((k) => d.kinds.has(k));
  let pool = cands.filter(sameKinds);
  if (pool.length === 0) {
    // Fall back to the best overlap when the kinds were only partly said.
    const scored = cands.map((f) => ({ f, s: f.kinds.filter((k) => d.kinds.has(k)).length - Math.abs(f.kinds.length - d.kinds.size) * 0.1 }))
      .filter((x) => x.s > 0).sort((a, b) => b.s - a.s);
    if (!scored.length) return null;
    pool = scored.filter((x) => x.s === scored[0].s).map((x) => x.f);
  }
  const fname = (f) => (f.filter ? f.filter.name : null);
  const exactFilter = pool.filter((f) => fname(f) === d.filter);
  if (exactFilter.length) pool = exactFilter;
  else return null;
  if (pool.length > 1 && d.key) { const p = pool.filter((f) => f.key === d.key); if (p.length) pool = p; }
  if (pool.length > 1) { const p = pool.filter((f) => f.inc === d.inc); if (p.length) pool = p; }
  if (pool.length > 1 && d.field) { const p = pool.filter((f) => f.field && f.field.join('.') === d.field); if (p.length) pool = p; }
  return pool[0].name;
}

function detectKey(text) {
  if (/\b(?:same|this|that|the|their|its|his|her|one)\s+device\b|\bdevice\s+(?:used|it)\b/.test(text)) return 'device';
  if (/\b(?:same|this|that|the|their|its|his|her|one)\s+card\b/.test(text)) return 'card';
  if (/\bpayee\b|\bpayee's\b|\brecipient\b|\breceiving\s+account\b|\bto\s+(?:this|that|the\s+same)\s+account\b/.test(text)) return 'payee';
  if (/\b(?:same|this|that|the|their|its|his|her)\s+account\b|\baccount\s+has\b/.test(text)) return 'account';
  if (/\bcustomer\b|\bthey\b|\btheir\b|\bthem\b|\bperson\b/.test(text)) return 'customer';
  return null;
}

// Returns a fact keyword for the leaf text (value tokens already removed), or UNKNOWN.
function detectFact(text, info) {
  const t = text;
  const win = info.win;
  const has = (re) => re.test(t);
  const kinds = info.kinds;
  const isFailed = has(/\bfail(?:ed|ing|s|ure|ures)?\b|\bunsuccessful(?:ly)?\b|did\s*n[o']?t\s+(?:work|succeed)|did\s+not\s+(?:work|succeed)|\bwrong\b/);
  const isOk = !isFailed && has(/\bsuccessful(?:ly)?\b|\bsucceeded\b|\bworked\b/);
  const sinceWords = has(/\bago\b|\bsince\b|\bhave\s+passed\b|\bhas\s+passed\b|\bpassed\s+since\b|\bhow\s+long\b|\belapsed\b|\btime\s+from\b/);
  const prevWords = has(/\b(?:latest|last|previous|prior|earlier|most\s+recent|preceding)\b/);

  // --- Features with a window: counts, sums, maxima, distinct values.
  if (win !== null) {
    let measure = 'count';
    let field = null;
    if (has(/\b(?:largest|biggest|highest|maximum|max|most\s+expensive|single\s+largest|top)\b/)) measure = 'max';
    else if (has(/\b(?:total|sum|added\s+up|combined|altogether|in\s+all|how\s+much|summed)\b/)) measure = 'sum';
    else if (has(/\b(?:different|distinct|separate|unique)\b/)) measure = 'distinct';
    let rest = t;
    if (measure === 'distinct') {
      const m = /\b(?:different|distinct|separate|unique)\s+(?:mfs\s+)?(devices?|accounts?|customers?|people|persons|users|agents?|senders?|payers?|sending\s+accounts?)\b/.exec(t);
      if (m) {
        const w = m[1];
        field = /device/.test(w) ? 'device_id' : /agent/.test(w) ? 'agent_id' : /customer|people|person|user/.test(w) ? 'customer.id' : 'account_id';
        rest = t.replace(m[0], ' ');
      }
    }
    let k = new Set(kinds);
    if (k.size === 0) {
      if (field === 'agent_id') k.add('MFS_CASHOUT');
      else if (has(/\bcard\b/)) k.add('CARD_TXN');
      else if (has(/\bpayee\b/) || field === 'account_id') k.add('TRANSFER');
      else if (field === 'device_id') k.add('LOGIN');
    }
    if (k.size === 0 && has(/\boutgoing\b/)) ['TRANSFER', 'MFS_CASHOUT', 'CARD_TXN', 'BILL_PAY'].forEach((x) => k.add(x));
    // "card" as the key of card features does not make a card-payment kind on its own.
    let filter = null;
    if (k.has('LOGIN') && k.size === 1) filter = isFailed ? 'failed' : isOk ? 'ok' : null;
    if (info.bigFilter) filter = 'big';
    if (info.smallFilter) filter = 'small';
    if (k.size === 1 && k.has('TRANSFER') && measure === 'sum' && has(/\bnever\s+paid|\bnew\s+payees?|first[-\s]time\s+payees?|not\s+paid\s+before|hadn'?t\s+paid|had\s+never|never\s+(?:been\s+)?paid|never\s+sent/)) filter = 'newpayee';
    const inc = info.inc || has(/\bincluding\s+(?:this|the\s+current)|\bcounting\s+(?:this|the\s+current)|\bthis\s+one\s+included|\bthis\s+one\s+too\b|\bplus\s+this\s+one|\bas\s+well\s+as\s+this\s+one|\bthis\s+one\s+(?:also\s+)?counts|\bincludes?\s+this\s+one|\bincluding\s+itself/)
      && !has(/\bnot\s+(?:counting|including)\b/);
    const key = detectKey(rest);
    const name = matchFeature({ measure, kinds: k, filter, win, inc, key, field });
    return name || UNKNOWN;
  }

  // --- Latest-value features.
  if (has(/\bmemo\b|\bnote\b|\bmessage\b|\bremark\b|\breference\s+text\b/) && prevWords && !has(/\bthis\s+(?:one|transfer|payment|cash-?\s?out)'?s?\s+memo\b/)) {
    if (kinds.has('MFS_CASHOUT')) return 'f.last_out_memo';
    return 'f.last_memo';
  }
  if (has(/\breset\b/) && has(/\bmethod\b|\bhow\b|\bway\b|\bvia\b|\bby\b|\bwith\b|\bthrough\b|\busing\b/) && !sinceWords) return 'f.last_reset_method';
  if (kinds.has('DEVICE_CHANGE') && has(/\bnew\s+device\b|\bdevice\s+(?:it|they|the\s+customer)\s+(?:moved|changed|switched)\s+to\b|\bchanged\s+to\b|\bmoved\s+to\b|\bswitched\s+to\b/) && !sinceWords) return 'f.new_device';

  // --- "Minutes since" features and day counts.
  if (sinceWords || has(/\bminutes?\b/)) {
    if (has(/\bbeneficiar/)) return 'counterparty.mins_since_beneficiary_add';
    if (kinds.has('SIM_SWAP') || has(/\bsim\b/)) return 'f.mins_since_sim_swap';
    if (kinds.has('DEVICE_CHANGE')) return 'f.mins_since_device_change';
    if (kinds.has('PASSWORD_RESET') || has(/\bpassword\b/)) return 'f.mins_since_reset';
    if (kinds.has('LOGIN') && isFailed) return 'f.mins_since_fail';
    if (kinds.has('LOGIN')) return 'f.mins_since_login';
    if (kinds.size >= 3 || has(/\boutgoing\b/)) return 'f.mins_since_out';
  }
  if (has(/\bfirst\s+(?:paid|sent|seen|payment|paying)|\bpaid\s+(?:this|the)\s+payee\s+for\s+the\s+first\s+time|first\s+time\s+(?:the\s+customer|they|this\s+customer)\s+paid/) && has(/\bdays?\b|\bago\b/) && !has(/\bdate\b/)) return 'counterparty.first_seen_days';
  if (has(/\bdate\b/) && has(/\bfirst\s+(?:paid|sent|seen)/)) return 'event.counterparty.first_seen';
  if (has(/\b(?:account|it)\s+(?:was\s+)?opened\b|\baccount\s+age\b|\bage\s+of\s+(?:the|their|this)\s+account\b|\baccount\s+is\s+.*\bdays?\s+old\b|\bdays?\s+old\b|\bdays?\s+since\s+(?:the\s+|their\s+)?account\s+was\s+opened\b|\bopened\b/)) return 'event.customer.account_age_days';
  if (has(/\blast\s+active\b|\binactive\b|\bactive\b|\blast\s+activity\b|\bdormant\s+for\b|\bsince\s+(?:the\s+customer|they)\s+(?:was|were)\s+last/)) return 'event.customer.last_active_days';

  // --- Built-in facts.
  if (has(/\bpercent\b|\bper\s?cent\b|%|\bpercentage\b/)) {
    return has(/\bmonthly\b|\baverage\b|\busual\b/) ? 'txn.amount_pct_of_monthly_avg' : UNKNOWN;
  }
  if (has(/\baverage\s+monthly\b|\bmonthly\s+average\b|\bavg\s+monthly\b|\baverage\s+outgoing\b|\busual\s+monthly\b/)) return 'event.customer.avg_monthly_out';
  if (has(/\bbalance\b|\bcould\s+still\s+spend\b|\bcan\s+still\s+spend\b|\bavailable\b|\bleft\s+to\s+spend\b/)) return 'account.balance';
  if (has(/\bhour\b|\bo'?clock\b|\btime\s+of\s+day\b/)) return 'txn.hour';
  if (has(/\bconfirmed\b|\bfraudster\b|\bknown\s+fraud/)) return 'counterparty.confirmed_fraud';
  if (has(/\bnever\s+(?:paid|sent|transferred|used)|\bnew\s+payee|\bpayee\s+(?:is|was)\s+new|\bfirst[-\s]time\s+payee|\bnot\s+paid\s+before|\bpaid\s+(?:this\s+payee\s+|them\s+|it\s+)?before|\bknown\s+payee|\bexisting\s+payee|\bpayee\s+is\s+new|\bis\s+new\b/)) return 'counterparty.is_new';
  if (has(/\bhome\b|\busual\s+(?:city|place|location|area|geo)\b|\bhome_geo\b/)) {
    return info.stringValue ? 'event.customer.home_geo' : 'txn.geo_is_home';
  }
  if (has(/\bage\s+band\b|\bage\s+group\b|\baged?\b/) || info.ageValue) return 'event.customer.age_band';
  if (has(/\bsegment\b/)) return 'event.customer.segment';
  if (has(/\brail\b|\brtgs\b|\bnpsb\b|\bbeftn\b|\binternal\b|\bsent\s+(?:by|over|via|through|using)\b/)) return 'event.rail';
  if (has(/\bmemo\b|\bnote\b|\bmessage\b|\bremark\b|\breference\s+text\b/)) return 'event.memo';
  if (has(/\bentry\s+mode\b|\bonline\b|\bpoint\s+of\s+sale\b|\bpos\b|\bin\s+person\b|\bin\s+a\s+shop\b/)) return 'event.entry_mode';
  if (has(/\bmerchant\b|\bsells\b|\bshop\b|\bstore\b/)) {
    if (has(/\bcountry\b|\bbased\b|\blocated\b/)) return 'event.merchant.country';
    if (has(/\bcategory\b|\bsells\b|\bkind\b|\btype\b/)) return 'event.merchant.category';
    return 'event.merchant.id';
  }
  if (has(/\bbiller\b|\bbill\s+(?:category|type|kind)|\bkind\s+of\s+bill\b|\btype\s+of\s+bill\b|\bbill\s+is\s+for\b/)) return 'event.biller_category';
  if (has(/\bremittance\b|\bsource\s+country\b|\bcame\s+from\b|\bsent\s+from\b|\bfrom\s+abroad\b/)) return 'event.source_country';
  if (has(/\bsalary\b|\bemployer\b|\bwho\s+paid\b|\bsource\b/)) return 'event.source';
  if (has(/\bagent\b/)) return 'event.agent_id';
  if (has(/\bverdict\b/)) return 'event.verdict';
  if (has(/\bpayee'?s?\b|\bcounterparty\b|\brecipient\b/)) {
    if (has(/\bbank\b/)) return 'event.counterparty.bank';
    if (has(/\bname\b|\bnamed\b|\bcalled\b/)) return 'event.counterparty.name';
    return 'event.counterparty.account_id';
  }
  if (has(/\bbeneficiar/)) {
    if (has(/\bbank\b/)) return 'event.beneficiary.bank';
    if (has(/\bname\b/)) return 'event.beneficiary.name';
    return 'event.beneficiary.account_id';
  }
  if (has(/\bcard\b/)) return 'event.card_id';
  if (has(/\bold\s+device\b|\bprevious\s+device\b/)) return 'event.old_device_id';
  if (has(/\bnew\s+device\b/)) return 'event.new_device_id';
  if (has(/\bdevice\b/)) return 'event.device_id';
  if (has(/\bmethod\b|\breset\b/)) return 'event.method';
  if (has(/\blog(?:in|ged\s+in|\s+in)\b/) && (isOk || isFailed || has(/\bsuccess\b/))) return 'event.success';
  if (has(/\bamount\b/)) return 'event.amount';
  if (has(/\btaka\b|\btk\b|\bbdt\b|\bworth\b|\bfor\s*$|\bsends?\b|\bpays?\b|\bpaying\b|\bsending\b/) && info.numeric) return 'event.amount';
  if (has(/\bcustomer\s+id\b|\bcustomer\s+is\b/) && info.stringValue) return 'event.customer.id';
  if (has(/\baccount\b/) && info.stringValue) return 'event.account_id';
  if (has(/\bcity\b|\bdistrict\b|\bplace\b|\blocation\b|\bmade\s+(?:from|in|at)\b|\bwhere\b|\bgeo\b/)) return 'event.geo';
  if ((info.stringValue || op_isList(info)) && has(/\bmade\b|\bhappened\b|\btook\s+place\b|\bdone\b/)) return 'event.geo';
  if (has(/\btype\b|\bkind\s+of\s+event\b/)) return 'event.type';
  return UNKNOWN;
}

const op_isList = (info) => info.isList === true;

const BOOL_FACTS = new Set(['counterparty.is_new', 'counterparty.confirmed_fraud', 'txn.geo_is_home', 'event.success']);

// Value implied by an assertion leaf with no explicit value ("it's a transfer to a payee they have never paid before").
function impliedBoolean(fact, t) {
  switch (fact) {
    case 'counterparty.is_new':
      if (/\bnever\b|\bnew\b|\bfirst[-\s]time\b|\bnot\s+paid\b|\bhasn'?t\s+paid|\bhas\s+not\s+paid|\bhave\s+not\s+paid|\bhaven'?t\s+paid/.test(t)) return true;
      return false;
    case 'counterparty.confirmed_fraud':
      return !/\bnot\s+(?:been\s+)?confirmed|\bnever\s+(?:been\s+)?confirmed|\bunconfirmed\b|\bisn'?t\b|\bnot\s+a\b/.test(t);
    case 'txn.geo_is_home':
      return !/\baway\s+from\b|\boutside\b|\bnot\s+(?:in|from|at|made)\b|\bother\s+than\b|\bdiffers?\b|\bdifferent\b|\belsewhere\b|\bisn'?t\b|\bnot\b/.test(t);
    case 'event.success':
      return !/\bfail|\bunsuccessful|\bdid\s*n[o']?t\b|\bnot\b/.test(t);
    default:
      return true;
  }
}

function interpretLeaf(leafText, lists, quotes) {
  let t = ` ${leafText} `;
  let op = null;
  let value;
  let valueItems = null;
  const info = { inc: false, win: null, kinds: new Set(), bigFilter: false, smallFilter: false, numeric: false, stringValue: false, ageValue: false };

  // Kinds and window.
  t = t.replace(/⟦kinds:([^⟧]+)⟧/g, (_, k) => { k.split('+').forEach((x) => info.kinds.add(x)); return ' kinds '; });
  for (const k of kindsIn(t)) info.kinds.add(k);
  t = t.replace(/⟦win:(\d+)⟧/g, (_, n) => { info.win = Number(n); return ' window '; });
  t = t.replace(/⟦inc⟧/g, () => { info.inc = true; return ' '; });

  // Comparisons.
  let cmps = [];
  t = t.replace(/⟦cmp:(\w+):(-?\d+)⟧/g, (_, o, n) => { cmps.push({ op: o, v: Number(n) }); return ' ⟦c⟧ '; });
  if (cmps.length > 1) {
    const big = cmps.findIndex((c) => (c.op === 'gte' && c.v === 10000) || (c.op === 'gt' && c.v === 9999));
    const isDeviceish = /\bdevice\b/.test(t);
    if (big >= 0 && isDeviceish) { info.bigFilter = true; cmps.splice(big, 1); }
    const small = cmps.findIndex((c) => (c.op === 'lte' && c.v === 100) || (c.op === 'lt' && c.v === 101));
    if (small >= 0 && /\bcard\b/.test(t) && cmps.length > 1) { info.smallFilter = true; cmps.splice(small, 1); }
  } else if (cmps.length === 1 && info.win !== null) {
    // "the number of card payments of 100 Taka or less on this card in the 10 minutes before this one is 3 or more"
    // always carries two comparisons; one comparison with a filter number is the comparison itself.
  }
  if (cmps.length >= 1) {
    const c = cmps[cmps.length - 1];
    op = c.op;
    value = c.v;
    info.numeric = true;
  }

  // Lists.
  const lm = /⟦list:(\d+)⟧/.exec(t);
  if (!op && lm) {
    const L = lists[Number(lm[1])];
    op = L.op;
    valueItems = L.items;
    info.stringValue = L.items.some((x) => x.t === 'str');
    info.isList = true;
    info.ageValue = L.items.some((x) => x.t === 'enum' && /^\d/.test(x.word || ''));
    info.numeric = L.items.some((x) => x.t === 'num');
  }
  t = t.replace(/⟦list:\d+⟧/g, ' ⟦l⟧ ');

  if (!op && /⟦missing⟧/.test(t)) { op = 'is_missing'; value = null; }
  t = t.replace(/⟦missing⟧/g, ' ');

  // Explicit eq / neq with a single value.
  const V = String.raw`(⟦q\d+⟧|⟦age:[^⟧]+⟧|the\s+number\s+-?\d+|the\s+string\s+⟦q\d+⟧|-?\d+|true|false|null)`;
  if (!op) {
    const neq = new RegExp(String.raw`\b(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than|is\s+anything\s+other\s+than|is\s+anything\s+but|does\s*n[o']?t\s+equal|does\s+not\s+equal|not\s+equal\s+to|other\s+than|is\s+not|isn't|was\s+not|wasn't|differs\s+from|is\s+different\s+from)\s+${V}`).exec(t);
    if (neq) {
      op = 'neq';
      const it = parseValueItem(neq[1].replace(/\s+/g, ' '), quotes);
      valueItems = [it];
      t = t.replace(neq[0], ' ');
    }
  }
  if (!op) {
    const eqRe = new RegExp(String.raw`\b(?:equals|is\s+equal\s+to|is\s+exactly|equal\s+to|exactly|is|was|are|were|be|of|at|from|in|by|to|called|named|with|reads|says)?\s*${V}`, 'g');
    let m;
    let found = null;
    while ((m = eqRe.exec(t))) found = m;
    if (found) {
      op = 'eq';
      const it = parseValueItem(found[1].replace(/\s+/g, ' '), quotes);
      valueItems = [it];
      t = t.replace(found[0], ' ');
    }
  }
  if (valueItems && op !== 'in' && op !== 'not_in' && op !== 'contains_any') {
    const it = valueItems[0];
    info.stringValue = it.t === 'str';
    info.numeric = it.t === 'num';
    info.ageValue = it.t === 'enum' && /^\d/.test(it.word || '');
  }

  t = t.replace(/\s+/g, ' ').trim();
  let fact = detectFact(t, info);

  // Assertions without an explicit value.
  if (!op) {
    if (BOOL_FACTS.has(fact)) {
      return { fact, op: 'eq', value: impliedBoolean(fact, t) };
    }
    // Published enum values said in plain words.
    for (const [re, v] of SEGMENT_WORDS) if (re.test(t)) return { fact: 'event.customer.segment', op: 'eq', value: v };
    const rail = /\b(rtgs|npsb|beftn|internal)\b/.exec(t);
    if (rail) return { fact: 'event.rail', op: 'eq', value: rail[1].toUpperCase() };
    if (/\bonline\b/.test(t)) return { fact: 'event.entry_mode', op: 'eq', value: 'ONLINE' };
    if (/\bpoint\s+of\s+sale\b|\bpos\b|\bin\s+person\b/.test(t)) return { fact: 'event.entry_mode', op: 'eq', value: 'POS' };
    const age = /⟦age:([^⟧]+)⟧/.exec(leafText);
    if (age) return { fact: 'event.customer.age_band', op: 'eq', value: age[1] };
    if (/\bverdict\b/.test(t) || /\b(fraud|legit)\b/.test(t)) {
      const v = /\bfraud\b/.test(t) ? 'FRAUD' : 'LEGIT';
      return { fact: 'event.verdict', op: 'eq', value: v };
    }
    // "it's an MFS cash-out", "the event is a card payment"
    if (/^(?:it|this|the\s+event|the\s+payment|the\s+transaction)\s*(?:'s|is|was)?\s*(?:an?\s+)?/.test(t) && info.kinds.size === 1) {
      return { fact: 'event.type', op: 'eq', value: [...info.kinds][0] };
    }
    if (fact === UNKNOWN && info.kinds.size === 1 && /^(?:it|this)\b/.test(t)) {
      return { fact: 'event.type', op: 'eq', value: [...info.kinds][0] };
    }
    return { fact, op: 'eq', value: true, unparsed: true };
  }

  if (fact === UNKNOWN && valueItems && valueItems.some((x) => x.t === 'enum')) {
    // Lists of plain enum words: infer the fact from the words.
    const w = valueItems.map((x) => x.word || '').join(' ');
    if (/\b(rtgs|npsb|beftn|internal)\b/.test(w)) fact = 'event.rail';
    else if (SEGMENT_WORDS.some(([re]) => re.test(w))) fact = 'event.customer.segment';
    else if (/\b(online|pos)\b/.test(w)) fact = 'event.entry_mode';
    else if (/^\d/.test(w)) fact = 'event.customer.age_band';
  }

  if (valueItems) {
    if (op === 'in' || op === 'not_in' || op === 'contains_any') value = valueItems.map((it) => toValue(fact, it));
    else value = toValue(fact, valueItems[0]);
  }
  return { fact, op, value };
}

function buildCondition(node, lists, quotes, warnings) {
  if (node.leaf !== undefined) {
    const r = interpretLeaf(node.leaf, lists, quotes);
    if (r.fact === UNKNOWN || r.unparsed) warnings.push(node.leaf);
    return { fact: r.fact, op: r.op, value: r.value };
  }
  if (node.all) return { all: node.all.map((n) => buildCondition(n, lists, quotes, warnings)) };
  if (node.any) return { any: node.any.map((n) => buildCondition(n, lists, quotes, warnings)) };
  if (node.not) return { not: buildCondition(node.not, lists, quotes, warnings) };
  throw new Error('bad node');
}

function compileText(text) {
  const { s, quotes } = prepare(text);
  const out = extractOutcome(s);
  const { s: masked, lists } = maskCondition(out.cond, quotes);
  const warnings = [];
  let when;
  if (!masked) {
    when = { all: [] };
  } else {
    const p = new Parser(tokenize(masked));
    const parts = [p.parseList()];
    let guard = 0;
    while (!p.done() && guard++ < 50) {
      // Leftover text: further conditions joined by "and".
      const before = p.i;
      p.separator();
      while (p.peek() === '.' || p.peek() === ')') p.i++;
      if (p.done()) break;
      const more = p.parseList();
      if (more.leaf !== '') parts.push(more);
      if (p.i === before) p.i++;
    }
    const tree = parts.length === 1 ? parts[0] : { all: parts };
    when = buildCondition(tree, lists, quotes, warnings);
  }
  return finish(out, when, warnings);
}

function finish(out, when, warnings) {
  return {
    when,
    then: { decision: out.decision, reason: out.reason, freeze: out.freeze },
    stop: out.stop,
    warnings,
  };
}

function compileRuleset(raw) {
  if (!raw || !Array.isArray(raw.rules)) throw new Error('bad ruleset');
  const rules = raw.rules.map((r) => {
    let compiled;
    try {
      compiled = compileText(r.text);
    } catch (e) {
      if (r.enabled === false) compiled = { when: { any: [] }, then: { decision: 'APPROVE', reason: 'NONE', freeze: false }, stop: false, warnings: [] };
      else throw e;
    }
    return { id: String(r.id), priority: Number(r.priority) || 0, enabled: r.enabled !== false, ...compiled };
  });
  rules.sort((a, b) => (a.priority - b.priority) || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  for (const r of rules) {
    if (r.enabled && r.warnings && r.warnings.length) {
      console.warn(`[compiler] rule ${r.id}: phrase(s) read as an undefined (missing) fact: ${JSON.stringify(r.warnings)}`);
    }
  }
  if (process.env.DEBUG_RULES) {
    for (const r of rules) console.error(JSON.stringify({ id: r.id, when: r.when, then: r.then, stop: r.stop, warnings: r.warnings }));
  }
  return { rules };
}

module.exports = { compileRuleset, compileText, UNKNOWN };
