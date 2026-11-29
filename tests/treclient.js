'use strict';
// TRE 客户端调用测试：下发 /parse、健康检查、失败回落
// 跑法：NODE_PATH=<cheerio 所在 node_modules> node tests/treclient.js
const http = require('node:http');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const assert = require('node:assert');

const treclient = require('../server/ebook/treclient');
const bus = require('../server/ebook/bus');
const store = require('../server/ebook/store');

let pass = 0;
const ok = (n) => {
  pass++;
  console.log('  ok  ' + n);
};

function startMock(handlerFn) {
  return new Promise((resolve) => {
    const srv = http.createServer((req, res) => {
      let body = '';
      req.on('data', (c) => (body += c));
      req.on('end', () => handlerFn(req, res, body));
    });
    srv.listen(0, '127.0.0.1', () => resolve({ srv, port: srv.address().port }));
  });
}

const listen = (srv) => new Promise((r) => srv.close(r));

async function main() {
  // 1. 正常接单
  const seen = {};
  const { srv, port } = await startMock((req, res, body) => {
    if (req.url === '/parse') {
      seen.path = req.url;
      seen.token = req.headers['x-api-token'];
      seen.body = JSON.parse(body || '{}');
      res.writeHead(202, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, accepted: true }));
      return;
    }
    res.writeHead(404);
    res.end('{}');
  });

  const r1 = await treclient.push({
    url: 'http://127.0.0.1:' + port,
    token: 'tok-1',
    serviceBase: 'http://127.0.0.1:1123',
    entry: { sha1: 'e'.repeat(40), name: '书一', format: 'epub', size: 1024 },
  });
  assert.equal(r1.ok, true);
  assert.equal(seen.path, '/parse');
  assert.equal(seen.token, 'tok-1');
  assert.equal(seen.body.sha1, 'e'.repeat(40));
  assert.equal(seen.body.output, 'md');
  assert.equal(seen.body.serviceBase, 'http://127.0.0.1:1123');
  assert.equal(seen.body.fileUrl, '/api/m/ebook/file/' + 'e'.repeat(40));
  ok('下发 /parse：字段、token、output=md 都对');

  // 2. health
  const h = await treclient.health('http://127.0.0.1:' + port);
  assert.equal(h.ok, false, 'mock 没实现 /health 应返回失败，不抛异常');
  ok('health 对未实现端点返回 ok=false 不崩');

  await listen(srv);

  // 3. 客户端 500 → push 失败
  const { srv: srv2, port: port2 } = await startMock((req, res) => {
    res.writeHead(500, { 'Content-Type': 'application/json' });
    res.end('{"ok":false,"error":"parse-failed"}');
  });
  const r2 = await treclient.push({ url: 'http://127.0.0.1:' + port2, token: 't', entry: { sha1: 'f'.repeat(40), format: 'pdf', name: 'x' } });
  assert.equal(r2.ok, false);
  assert.equal(r2.error, 'parse-failed');
  ok('客户端 500 → push 返回 ok=false');

  // 4. 不可达
  const r3 = await treclient.push({ url: 'http://127.0.0.1:1', token: 't', entry: { sha1: 'g'.repeat(40), format: 'txt', name: 'y' }, timeoutMs: 2000 });
  assert.equal(r3.ok, false);
  ok('客户端不可达 → ok=false，不抛异常');
  await listen(srv2);

  // 5. dispatch 走上客户端（成功接单后状态为 tre-client）
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'tre-treclient-'));
  const { srv: srv3, port: port3 } = await startMock((req, res) => {
    res.writeHead(202, { 'Content-Type': 'application/json' });
    res.end('{"ok":true}');
  });
  const sha = 'h'.repeat(40);
  const entry = { sha1: sha, name: '客户端书', format: 'epub', size: 2048, file: 'x', status: 'new' };
  store.upsertEntry(dataDir, entry);
  const ctx = {
    dataDir,
    config: () => ({ ebookEnabled: true, ebookMode: 'proxy', treClientUrl: 'http://127.0.0.1:' + port3, serviceBase: 'http://127.0.0.1:1123' }),
    token: () => 'tok-2',
    log: () => {},
    remote: { listDevices: () => [], create: () => ({ id: 'j', promise: Promise.resolve({ ok: true }) }), abandon: () => {} },
  };
  bus.dispatch(ctx, entry);
  await new Promise((r) => setTimeout(r, 150));
  const row = store.getEntry(dataDir, sha);
  assert.equal(row.source, 'tre-client');
  assert.equal(row.status, 'parsing');
  ok('dispatch 优先下发 TRE 客户端，状态 tre-client/parsing');
  await listen(srv3);

  // 6. 客户端失败 → 回落本地（fallbackReason 带 tre-client-）
  const { srv: srv4, port: port4 } = await startMock((req, res) => {
    res.writeHead(500);
    res.end('{"ok":false,"error":"boom"}');
  });
  const sha2 = 'i'.repeat(40);
  const e2 = { sha1: sha2, name: '回落书', format: 'epub', size: 1024, file: '', status: 'new' };
  store.upsertEntry(dataDir, e2);
  bus.dispatch(
    { ...ctx, config: () => ({ ebookEnabled: true, ebookMode: 'proxy', treClientUrl: 'http://127.0.0.1:' + port4 }) },
    e2
  );
  await new Promise((r) => setTimeout(r, 200));
  const row2 = store.getEntry(dataDir, sha2);
  assert.equal(row2.fallbackReason, 'tre-client-boom');
  ok('客户端失败 → 回落本地，原因 tre-client-boom');
  await listen(srv4);

  console.log('\n全部通过：' + pass + ' 项。数据目录：' + dataDir);
}

main().catch((e) => {
  console.error('失败：', e);
  process.exit(1);
});
