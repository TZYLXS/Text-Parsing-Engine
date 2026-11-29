'use strict';
// 客户端代理统一输出 MD：把客户端回传的 Markdown 归一成章节 + 段落块
// 目的：客户端（手机）负责 EPUB/MOBI/PDF/TXT/MD 的解码，服务端只做 MD 分章与渲染
const { mdToChapters, esc } = require('../markdown');

/** 去掉 BOM / CRLF / 零宽字符，压掉 3 个以上空行 */
function normalizeMd(src) {
  return String(src == null ? '' : src)
    .replace(/^\uFEFF/, '')
    .replace(/\r\n?/g, '\n')
    .replace(/[\u200B-\u200D\uFEFF]/g, '')
    .replace(/\n{3,}/g, '\n\n')
    .trimEnd();
}

/**
 * 单章 MD → 段落块（k/t）。不切章，标题降级保留。
 * 客户端回传单章时不要用 # / ## 作标题（会被当章名），用 ### 及以下。
 */
function mdToBlocks(md) {
  const lines = normalizeMd(md).split('\n');
  const out = [];
  let i = 0;
  let inFence = false;
  while (i < lines.length) {
    const line = lines[i];
    if (/^\s*```/.test(line)) {
      inFence = !inFence;
      const lang = line.replace(/^\s*```/, '').trim();
      const buf = [];
      i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) buf.push(lines[i++]);
      i++;
      if (buf.length) out.push({ k: 'pre', t: (lang ? lang + '\n' : '') + buf.join('\n') });
      continue;
    }
    const t = line.trim();
    if (!t) {
      i++;
      continue;
    }
    if (/^(---|\*\*\*|___)$/.test(t)) {
      out.push({ k: 'hr', t: '' });
      i++;
      continue;
    }
    if (/^>/.test(t)) {
      const buf = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) buf.push(lines[i++].replace(/^\s*>\s?/, ''));
      out.push({ k: 'quote', t: buf.join(' ') });
      continue;
    }
    if (/^([-*+]|\d+\.)\s+/.test(t)) {
      const items = [];
      while (i < lines.length && /^\s*([-*+]|\d+\.)\s+/.test(lines[i])) {
        items.push(lines[i++].replace(/^\s*([-*+]|\d+\.)\s+/, ''));
      }
      out.push({ k: 'p', t: '· ' + items.join(' ') });
      continue;
    }
    const h = /^(#{1,6})\s+(.*)$/.exec(t);
    if (h) {
      out.push({ k: 'h' + h[1].length, t: h[2].trim() });
      i++;
      continue;
    }
    // 表格：整行保留为纯文本，避免渲染成乱码
    if (t.includes('|') && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|/.test(lines[i + 1])) {
      i += 2;
      while (i < lines.length && /^\s*\|/.test(lines[i])) {
        out.push({ k: 'p', t: lines[i].trim().replace(/\|/g, ' ') });
        i++;
      }
      continue;
    }
    if (/^!\[/.test(t)) {
      const alt = /^!\[([^\]]*)\]/.exec(t);
      out.push({ k: 'img', t: (alt && alt[1]) || '' });
      i++;
      continue;
    }
    const buf = [];
    while (i < lines.length && lines[i].trim() && !/^\s*(#{1,6}\s|```|>|([-*+]|\d+\.)\s|---)/.test(lines[i])) {
      buf.push(lines[i++]);
    }
    out.push({ k: 'p', t: buf.join(' ').replace(/[*`_]/g, '') });
  }
  return out.filter((p) => p.t || p.k === 'hr');
}

/** 整本 MD → 章节（按 # / ## 切；没有标题就整本单章） */
function mdBookToChapters(md, fallbackTitle) {
  const chapters = mdToChapters(normalizeMd(md), fallbackTitle);
  return chapters.map((ch, i) => ({
    title: String(ch.title || fallbackTitle || `第 ${i + 1} 章`).slice(0, 120),
    level: 1,
    paragraphs: ch.paragraphs && ch.paragraphs.length ? ch.paragraphs : [{ k: 'p', t: '（空章）' }],
  }));
}

/** 客户端只回传「章节标题列表」时，用它生成占位 toc */
function tocFromTitles(titles, fallbackTitle) {
  const list = Array.isArray(titles) ? titles : [];
  return list.map((t, i) => ({
    id: 'ch' + String(i + 1).padStart(4, '0'),
    title: String((t && (t.title || t)) || `${fallbackTitle || '正文'} ${i + 1}`).slice(0, 120),
    level: Math.max(1, Math.min(6, Number(t && t.level) || 1)),
    index: i,
  }));
}

/** 章节 MD 合成整本 MD（导出/在线阅读用） */
function bookToMd(book, chapters) {
  const head = [];
  const meta = (book && book.meta) || {};
  if (meta.title || book && book.name) head.push('# ' + (meta.title || book.name));
  if (meta.author) head.push('> 作者：' + meta.author);
  head.push('');
  const body = [];
  for (const ch of chapters || []) {
    body.push('## ' + (ch.title || '第 ' + (ch.index + 1) + ' 章'));
    body.push('');
    for (const p of ch.paragraphs || []) {
      const k = p.k || 'p';
      const t = String(p.t || '');
      if (k === 'hr') body.push('---');
      else if (k === 'img') body.push(t ? `![${esc(t)}]()` : '![]()');
      else if (k === 'quote') body.push('> ' + t);
      else if (k === 'pre') body.push('```\n' + t + '\n```');
      else if (/^h[1-6]$/.test(k)) body.push(k.replace('h', '#'.repeat(1)).slice(0, 0) + '#'.repeat(Math.min(6, Number(k[1]) + 1)) + ' ' + t);
      else body.push(t);
      body.push('');
    }
  }
  return head.concat(body).join('\n');
}

module.exports = { normalizeMd, mdToBlocks, mdBookToChapters, tocFromTitles, bookToMd };
