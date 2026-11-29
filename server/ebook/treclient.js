'use strict';
// 外部 TRE 解析客户端：服务端只下发与存储，解析在客户端模块里做
//   服务端 → 客户端  POST /parse
//   客户端 → 服务端  POST /api/m/ebook/part（由客户端直接回传）
const http = require('node:http');
const https = require('node:https');
const { URL } = require('node:url');

function postJson(target, body, headers, timeoutMs) {
  return new Promise((resolve) => {
    let url;
    try {
      url = new URL(target);
    } catch {
      resolve({ ok: false, error: 'bad-url' });
      return;
    }
    const lib = url.protocol === 'https:' ? https : http;
    const data = Buffer.from(JSON.stringify(body), 'utf8');
    const req = lib.request(
      {
        protocol: url.protocol,
        hostname: url.hostname,
        port: url.port,
        path: url.pathname + url.search,
        method: 'POST',
        headers: { 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': data.length, ...headers },
        timeout: timeoutMs,
      },
      (res) => {
        const chunks = [];
        res.on('data', (c) => chunks.push(c));
        res.on('end', () => {
          let payload = {};
          try {
            payload = JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}');
          } catch {
            payload = { raw: Buffer.concat(chunks).toString('utf8').slice(0, 200) };
          }
          if (res.statusCode >= 200 && res.statusCode < 300 && payload.ok !== false) {
            resolve({ ok: true, status: res.statusCode, data: payload });
          } else {
            resolve({ ok: false, status: res.statusCode, error: payload.error || 'http-' + res.statusCode, data: payload });
          }
        });
      }
    );
    req.on('timeout', () => req.destroy(new Error('timeout')));
    req.on('error', (e) => resolve({ ok: false, error: e.message || 'network' }));
    req.write(data);
    req.end();
  });
}

/**
 * 把一本派给外部解析客户端（异步接单，正文由客户端回传 part 接口）
 * @returns {Promise<{ok:boolean, accepted?:boolean, error?:string}>}
 */
async function push(options) {
  const { url, token, serviceBase, entry, timeoutMs = 15000, log } = options;
  const target = String(url).replace(/\/+$/, '') + '/parse';
  const payload = {
    sha1: entry.sha1,
    name: entry.name,
    format: entry.format,
    size: entry.size || 0,
    fileUrl: `/api/m/ebook/file/${entry.sha1}`,
    token: token || '',
    serviceBase: String(serviceBase || '').replace(/\/+$/, ''),
    output: 'md',
    schema: 'fnreader.ebook.v1',
  };
  const r = await postJson(target, payload, { 'X-Api-Token': token || '' }, timeoutMs);
  if (log) {
    log(`[ebook] TRE 客户端 ${r.ok ? '接单' : '失败'} ${entry.name} ${r.error || ''}`);
  }
  return r;
}

/** 健康检查：客户端是否在线、支持哪些格式（GET /health） */
function health(url, timeoutMs = 5000) {
  return new Promise((resolve) => {
    let u;
    try {
      u = new URL(String(url).replace(/\/+$/, '') + '/health');
    } catch {
      resolve({ ok: false, error: 'bad-url' });
      return;
    }
    const lib = u.protocol === 'https:' ? https : http;
    const req = lib.request(
      { protocol: u.protocol, hostname: u.hostname, port: u.port, path: u.pathname, method: 'GET', timeout: timeoutMs },
      (res) => {
        const chunks = [];
        res.on('data', (c) => chunks.push(c));
        res.on('end', () => {
          try {
            resolve({ ok: res.statusCode === 200, data: JSON.parse(Buffer.concat(chunks).toString('utf8')) });
          } catch {
            resolve({ ok: false, error: 'bad-json' });
          }
        });
      }
    );
    req.on('timeout', () => req.destroy(new Error('timeout')));
    req.on('error', (e) => resolve({ ok: false, error: e.message || 'network' }));
    req.end();
  });
}

module.exports = { push, health, postJson };
