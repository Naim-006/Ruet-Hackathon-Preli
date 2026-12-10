'use strict';
// HTTP layer: GET /health and POST /decide (Problem Statement §5). No dependencies.

const http = require('http');
const { handleEvent } = require('./sessions');

const MAX_BODY = 1 << 20;

function send(res, status, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(status, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) });
  res.end(body);
}

function createServer() {
  return http.createServer((req, res) => {
    const path = (req.url || '/').split('?')[0].replace(/\/+$/, '') || '/';

    if (path === '/health' && (req.method === 'GET' || req.method === 'HEAD')) {
      return send(res, 200, { status: 'ok' });
    }
    if (path === '/' && req.method === 'GET') {
      return send(res, 200, { service: 'night-watch', endpoints: ['GET /health', 'POST /decide'] });
    }
    if (path !== '/decide') return send(res, 404, { error: 'NOT_FOUND' });
    if (req.method !== 'POST') return send(res, 405, { error: 'METHOD_NOT_ALLOWED' });

    const chunks = [];
    let size = 0;
    let aborted = false;
    req.on('data', (c) => {
      size += c.length;
      if (size > MAX_BODY) { aborted = true; send(res, 400, { error: 'MALFORMED_JSON' }); req.destroy(); return; }
      chunks.push(c);
    });
    req.on('end', () => {
      if (aborted) return;
      let ev;
      try {
        ev = JSON.parse(Buffer.concat(chunks).toString('utf8'));
      } catch (e) {
        return send(res, 400, { error: 'MALFORMED_JSON' });
      }
      if (ev === null || typeof ev !== 'object' || Array.isArray(ev)) return send(res, 400, { error: 'MALFORMED_JSON' });
      handleEvent(ev).then(
        (r) => send(res, r.status, r.body),
        (e) => { console.error('decide failed', e); send(res, 500, { error: 'INTERNAL' }); },
      );
    });
  });
}

if (require.main === module) {
  // Stay up for the whole evaluation window: log and continue on unexpected errors.
  process.on('uncaughtException', (e) => console.error('uncaughtException', e));
  process.on('unhandledRejection', (e) => console.error('unhandledRejection', e));
  const port = Number(process.env.PORT) || 8080;
  const server = createServer();
  server.keepAliveTimeout = 65000;
  server.headersTimeout = 66000;
  server.listen(port, '0.0.0.0', () => console.log(`night-watch listening on :${port}`));
}

module.exports = { createServer };
