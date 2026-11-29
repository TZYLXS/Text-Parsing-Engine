'use strict';
// 调度测试：代理名单 / PDF 体积阈值 / 无设备兜底
// 跑法：NODE_PATH=<cheerio 所在 node_modules> node tests/dispatch.js
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const assert = require('node:assert');

const bus = require('../server/ebook/bus');
const store = require('../server/ebook/store');

const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'tre-dispatch-'));
let pass = 0;
const ok = (n) => {
  pass++;
  console.log('  ok  ' + n);
};

function ctx(cfg) {
  return {
    dataDir,
    config: () => cfg,
    token: () => 'test-token',
    log: () => {},
    remote: {
      listDevices: () => [],
      create: () => ({ id: 'job-1', promise: Promise.resolve({ ok: true, data: {} }) }),
      abandon: () => {},
    },
  };
}

function makeEntry(sha1, format, sizeMB) {
  const e = { sha1, name: 'sample-' + sha1, format, size: sizeMB * 1024 * 1024, file: '', status: 'new' };
  store.upsertEntry(dataDir, e);
  return e;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  // 1. 名单外格式 → server-format
  const s1 = '1'.repeat(40);
  bus.dispatch(ctx({ ebookEnabled: true, ebookMode: 'proxy', clientProxyFormats: ['epub', 'mobi'] }), makeEntry(s1, 'docx', 1));
  await sleep(50);
  let row = store.getEntry(dataDir, s1);
  assert.equal(row.fallbackReason, 'server-format');
  ok('名单外格式走 server-format');

  // 2. PDF 超阈值 → pdf-too-large
  const s2 = '2'.repeat(40);
  bus.dispatch(ctx({ ebookEnabled: true, ebookMode: 'proxy', clientProxyPdfMaxMB: 20 }), makeEntry(s2, 'pdf', 35));
  await sleep(50);
  row = store.getEntry(dataDir, s2);
  assert.equal(row.fallbackReason, 'pdf-too-large');
  ok('35MB PDF 超过 20MB 阈值 → pdf-too-large');

  // 3. 阈值内 + 无设备 → no-device
  const s3 = '3'.repeat(40);
  bus.dispatch(ctx({ ebookEnabled: true, ebookMode: 'proxy', clientProxyPdfMaxMB: 20 }), makeEntry(s3, 'pdf', 8));
  await sleep(50);
  row = store.getEntry(dataDir, s3);
  assert.equal(row.fallbackReason, 'no-device');
  ok('8MB PDF 在阈值内但无设备 → no-device');

  // 4. TXT 默认在名单里，无设备同样走软总线判定
  const s4 = '4'.repeat(40);
  bus.dispatch(ctx({ ebookEnabled: true, ebookMode: 'proxy' }), makeEntry(s4, 'txt', 1));
  await sleep(50);
  row = store.getEntry(dataDir, s4);
  assert.equal(row.fallbackReason, 'no-device');
  ok('TXT 默认在代理名单内（无设备 → no-device）');

  // 5. local 模式 → local-mode
  const s5 = '5'.repeat(40);
  bus.dispatch(ctx({ ebookEnabled: true, ebookMode: 'local' }), makeEntry(s5, 'epub', 2));
  await sleep(50);
  row = store.getEntry(dataDir, s5);
  assert.equal(row.fallbackReason, 'local-mode');
  ok('local 模式不派手机 → local-mode');

  // 6. 关掉全部代理 → 任何格式都 server-format
  const s6 = '6'.repeat(40);
  bus.dispatch(ctx({ ebookEnabled: true, ebookMode: 'proxy', clientProxyFormats: [] }), makeEntry(s6, 'pdf', 5));
  await sleep(50);
  row = store.getEntry(dataDir, s6);
  // 空数组回退默认名单（epub/mobi/pdf/txt/md），所以 pdf 仍派发；此处断言不被当 server-format
  assert.notEqual(row.fallbackReason, 'server-format');
  ok('clientProxyFormats 为空时回退默认名单');

  console.log('\n全部通过：' + pass + ' 项。数据目录：' + dataDir);
}

main().catch((e) => {
  console.error('失败：', e.message);
  process.exit(1);
});
