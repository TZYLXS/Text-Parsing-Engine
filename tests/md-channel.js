'use strict';
// MD 通道自测：模拟客户端回传 MD → 服务端切章 → ebook:// 渲染
// 跑法：node tests/md-channel.js
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const assert = require('node:assert');

const local = require('../server/ebook/local');
const render = require('../server/ebook/render');
const store = require('../server/ebook/store');
const { mdToBlocks } = require('../server/ebook/mdbook');

const SCHEMA = 'fnreader.ebook.v1';
const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'tre-md-'));
let pass = 0;
const ok = (name) => {
  pass++;
  console.log('  ok  ' + name);
};

function entry(sha1, format, name) {
  return { sha1, name, format, file: '', size: 1000 };
}

// ---------- 1. 分章 MD ----------
const sha1 = 'a'.repeat(40);
local.acceptPart(dataDir, entry(sha1, 'epub', '测试书'), 0, 2, {
  schema: SCHEMA,
  sha1,
  format: 'epub',
  meta: { title: '测试书', author: '某人' },
  toc: [{ title: '第一章 起点', level: 1 }, { title: '第二章 转折', level: 1 }],
});
const r1 = local.acceptPart(dataDir, entry(sha1, 'epub', '测试书'), 1, 2, {
  schema: SCHEMA,
  sha1,
  chapters: [
    { index: 0, md: '正文第一段。\n\n### 小节标题\n\n> 引用一句\n\n- 列表甲\n- 列表乙' },
    { index: 1, md: '第二章正文。\n\n---\n\n最后一段。' },
  ],
});
assert.equal(r1.complete, true);
ok('分章 MD 两片收齐 → complete');

let book = store.readBook(dataDir, sha1);
assert.equal(book.toc.length, 2);
assert.equal(book.source, 'device');
ok('book.json 目录 2 章，source=device');

let c0 = render.content(dataDir, sha1, 0);
assert.ok(c0.paragraphs.some((p) => p === '正文第一段。'), '第一章正文应存在');
assert.ok(c0.paragraphs.includes('「引用一句」'), '引用应渲染成「」');
assert.ok(c0.paragraphs.some((p) => p.startsWith('· 列表甲')), '列表应转 · 前缀');
assert.ok(c0.paragraphs.includes('小节标题'), '### 小标题应保留');
ok('第一章渲染：段落/引用/列表/小标题都对');

let c1 = render.content(dataDir, sha1, 1);
assert.ok(c1.paragraphs.includes('· · ·'), '--- 应渲染成分隔');
ok('第二章渲染：分隔线对');

const t = render.toc(dataDir, sha1);
assert.equal(t.total, 2);
assert.equal(t.via, 'ebook-json');
ok('目录接口 2 章');

const m = render.md(dataDir, sha1);
assert.ok(m.text.startsWith('# 测试书'), '整本 MD 应以书名开头');
assert.ok(m.text.includes('## 第一章 起点'), '整本 MD 应含章标题');
assert.ok(m.text.includes('引用一句'), '整本 MD 应含正文');
ok('整本 MD 导出正常，长度 ' + m.text.length + ' 字符');

// ---------- 2. 整本 MD 一次回传 ----------
const sha2 = 'b'.repeat(40);
const r2 = local.acceptPart(dataDir, entry(sha2, 'pdf', '扫描书'), 0, 1, {
  schema: SCHEMA,
  sha1: sha2,
  format: 'pdf',
  meta: { title: '扫描书' },
  md: '# 第一页\n\n这一页有文字。\n\n## 第二页\n\n这一页也有。',
});
assert.equal(r2.complete, true);
ok('整本 MD 单次回传 → complete');
const b2 = store.readBook(dataDir, sha2);
assert.equal(b2.toc.length, 2, '应切成 2 章');
assert.equal(b2.stats.mdChars > 0, true);
ok('整本 MD 切章 2 章，mdChars=' + b2.stats.mdChars);

// ---------- 3. 老 paragraphs 通道仍可用 ----------
const sha3 = 'c'.repeat(40);
local.acceptPart(dataDir, entry(sha3, 'mobi', '老客户端'), 0, 1, {
  schema: SCHEMA,
  sha1: sha3,
  toc: [{ title: '唯一章' }],
});
local.acceptPart(dataDir, entry(sha3, 'mobi', '老客户端'), 1, 2, {
  schema: SCHEMA,
  sha1: sha3,
  chapters: [{ index: 0, paragraphs: [{ k: 'p', t: '旧格式段落' }] }],
});
const c3 = render.content(dataDir, sha3, 0);
assert.deepEqual(c3.paragraphs, ['旧格式段落']);
ok('老 paragraphs 通道未回归破坏');

// ---------- 4. part0 锁 ----------
let locked = false;
try {
  local.acceptPart(dataDir, entry(sha1, 'epub', '测试书'), 0, 2, { schema: SCHEMA, sha1, toc: [{ title: '重传' }] });
} catch (e) {
  locked = e.code === 'toc-locked';
}
assert.equal(locked, true);
ok('part0 重传被 toc-locked 挡住');

// ---------- 5. mdToBlocks 单测 ----------
const blocks = mdToBlocks('```js\nconst a = 1;\n```\n\n普通段落');
assert.equal(blocks.length, 2);
assert.equal(blocks[0].k, 'pre');
ok('代码块 → k=pre，普通段 → k=p');

console.log('\n全部通过：' + pass + ' 项。数据目录：' + dataDir);
