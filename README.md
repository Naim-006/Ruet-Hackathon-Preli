# Night Watch: real-time fraud rule engine

This is our submission for the RUET CSE Fest 2K27 BYTE CITY AI Hackathon, Mission 01 (online preliminary).

It is one HTTP service with two endpoints. The grader streams simulated banking nights to it. For every event the service:

- puts the event back into its night's `seq` order;
- keeps that night's ledger: balances, holds, freezes and history;
- compiles the risk desk's **spoken English rules** into exact rules;
- returns the single correct decision, synchronously.

It uses Node.js (18 or later) and has **zero dependencies**: only `http` from the standard library. `requirements.txt` only documents this; there are no pip packages. There is no database and no external API. The rule compiler is a deterministic, hand-written parser, so the same night always produces the same answers.

## Endpoints

| Method | Path | Response |
|---|---|---|
| GET | `/health` | `200 {"status":"ok"}` |
| POST | `/decide` | One event in (Problem Statement §7), one decision out (§8) |

```bash
curl https://<base-url>/health
# {"status":"ok"}

curl -X POST https://<base-url>/decide -H 'Content-Type: application/json' -d '{
  "session_id":"S-1","seq":1,"type":"SESSION_START","ts":"2026-12-10T22:30:00+06:00","received_at":"2026-12-10T22:30:00+06:00",
  "config":{"night_start":"2026-12-10T22:30:00+06:00","night_end":"2026-12-11T04:00:00+06:00","hold_capacity_per_hour":5,"gap_timeout_ms":1500,
    "accounts":[{"account_id":"A-1","customer_id":"C-1","balance":80000}],
    "rules":{"version":"R-1","default":{"decision":"APPROVE","reason":"NONE"},"rules":[
      {"id":"R-1","priority":10,"enabled":true,"text":"If the amount is 50000 Taka or more, hold it for the analysts as an account takeover, and keep checking the rest."}]}}}'
# {"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}
```

A money-out event returns a response like this:

```json
{"decision":"HOLD","reason_codes":["ACCOUNT_TAKEOVER"],"matched_rules":["R-ATO-03"],"actions":[],
 "balance_after":65000,
 "facts":{"f.mins_since_sim_swap":15,"counterparty.is_new":true,"f.out_count_10m":0,"f.failed_logins_45m":2},
 "explanation":"HOLD by R-ATO-03 (ACCOUNT_TAKEOVER); facts: ..."}
```

An error returns `400 | 409 | 422` with `{"error":"<CODE>"}`. The codes are `MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`, `PAYLOAD_MISMATCH`, `STALE_SEQ` and `COMPILATION_FAILED`.

## How it works

| File | Responsibility |
|---|---|
| `src/server.js` | HTTP routing, JSON parsing, `MALFORMED_JSON` |
| `src/validate.js` | Stateless validation of the envelope and per-type fields; timestamp parsing (`YYYY-MM-DDTHH:MM:SS+06:00`) |
| `src/sessions.js` | Per-night ordering, duplicate handling (same response, or `PAYLOAD_MISMATCH`), gap timeout, `STALE_SEQ`, `UNKNOWN_SESSION` / `UNKNOWN_ACCOUNT` |
| `src/engine.js` | Bank mechanics: the 7-step pipeline (§10.2), ledger, holds and hourly capacity, analyst verdicts, confirmed-fraud payees, freezes, INTERNAL transfers |
| `src/features.js` | All built-in facts and all 40+ features of the keyword table, defined as data (measure, kinds, key, filter, window, whether the current event counts) |
| `src/conditions.js` | Exact operator semantics: strict types; missing facts make every leaf false except `is_missing`; NFC and lower-casing for `contains_any` |
| `src/compiler.js` | English rule text compiled into `{when, then, stop}` |

**Ordering.** Each night keeps `next`, the seq it expects. An event that arrives early waits, with its HTTP request held open, until the missing seqs arrive. If one doesn't arrive within `gap_timeout_ms`, that seq is given up and processing moves on. A late copy of a given-up seq gets `409 STALE_SEQ`. Node runs on one thread and processing is synchronous, so each event is applied atomically. That makes concurrent rushes on one account safe without locks.

**Rule compiler.** It works in five steps:

1. Replace quoted values with placeholders, keeping their exact text.
2. Read the outcome from the fixed outcome words (decide / reason / freeze / stop) and cut it out of the text.
3. Mask multi-word constructs that contain "and", "or" or commas: `50000 or more`, kind lists like "(transfers, MFS cash-outs, card payments or bill payments)", value lists like `is one of …`, and windows like `in the N minutes before this one`.
4. Parse the grouping skeleton: `both … and`, `either … or`, `all of these:`, `any one of these:`, `three things:`, `it is not the case that`.
5. Map each leaf to a keyword by meaning. For a feature, it identifies the measure, event kinds, key, filter, window and whether the current event counts, then looks the feature up in the table. Something the table does not define (a risk score, an undefined window) becomes a fact that always reads as missing, as Rule Language §1.6 item 5 requires.

## Tests

| File | What it covers |
|---|---|
| `test/mechanics.test.js` | Validation codes, duplicates, `PAYLOAD_MISMATCH`, gap timeout and `STALE_SEQ`, out-of-order waves, a 30-request rush, holds and hourly capacity, verdicts, confirmed-fraud payees, freezes, INTERNAL transfers, features across a `RULES_UPDATE`, 422 handling |
| `test/compiler.test.js` | About 70 rule texts in the desk's conventions, covering every family, and their exact compiled form |
| `test/robustness.test.js` | 300 fuzzed events (never a 500, never non-JSON); 20 concurrent nights with bursts (exact balances, low latency) |
| `test/replay.js` | Replays `Night_Watch_Night_0.json` and compares every graded field, locally or against a deployed URL |

**Reliability.** An unexpected error on one event is answered with the ruleset default and never stalls the night. Process-level handlers keep the server up. Rule phrases that map to no keyword are logged as `[compiler] ...` warnings.

## Interpretation choices (ambiguities in the statement)

1. **Several matched rules.** The final decision is the most severe one: DECLINE > HOLD > APPROVE. §10.2 step 6 says "any matched DECLINE rule", which implies this. `reason_codes` holds the reasons of all matched rules in evaluation order, deduplicated, with `NONE` dropped when other reasons exist. When no rule matches, it is the default's decision and reason.
2. **Duplicates** are compared on the whole payload except `received_at`, which is network metadata.
3. **Validation order** is: JSON, envelope, type, fields, session, account, then duplicate/stale. The statement guarantees that each invalid event has exactly one problem, so the order rarely matters.
4. **Lost events.** When the gap timeout fires, every missing seq below the lowest waiting event is given up at once. Two lost events in a row therefore cost one timeout, not two.
5. **Timestamps** must have the exact `+06:00` form. Any other form is `INVALID_FIELD`.

## Run, test, deploy

```bash
npm start                 # PORT env var, default 8080
npm test                  # mechanics, compiler, fuzz and load tests, then replays Night 0
node test/replay.js Night_Watch_Night_0.json https://<base-url>   # replay against a deployment
```

**Deploy.** It runs on any host that runs Node or Docker: Render, Railway, Fly.io, a VPS, and so on.

- **Render:** create a Web Service from this repo. The build command is `true` (there is nothing to install), the start command is `node src/server.js`, and the health check path is `/health`.
- **Docker:** `docker build -t night-watch . && docker run -p 8080:8080 night-watch`.

There are two requirements:
- **Run exactly one always-on instance.** Night state lives in memory. With several instances, the events of a night would be split across them. If the instance sleeps or restarts, the nights in progress are lost.
- **Use a plan that does not spin down when idle.** On a free tier that sleeps, schedule an external ping to `/health` every 5 minutes. Otherwise a request that wakes the instance may take longer than the grader's 8-second limit.

No environment variables are needed except `PORT`, which the host provides.
