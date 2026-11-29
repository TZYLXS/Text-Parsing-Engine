#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TRE 代理端（Python）

替代原来的网页/手机端解析：直接跑在 NAS 或服务器上，纯命令行进程。

流程：
  1. GET  /api/m/remote/pending         领 ebook-parse 任务（长轮询，同时完成设备报到）
  2. GET  /api/m/ebook/file/<sha1>      下载原文件（带 X-Api-Token）
  3. 本地解析 EPUB / MOBI / PDF / TXT / MD → chapter 列表
  4. POST /api/m/ebook/part?...         先 part0（目录），再正文分片（chapters[].md）
  5. POST /api/m/remote/result          回 {ok, data:{chapters,parts,chars}, deviceId}

依赖：标准库即可；PDF 额外需要 pypdf（或系统 pdftotext / Ghostscript）。

用法：
  python tre_proxy.py --config tre_proxy.json
  python tre_proxy.py --server http://127.0.0.1:1123 --token xxx --once
  python tre_proxy.py --selftest
"""

from __future__ import annotations

import argparse
import gzip
import html.parser
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SCHEMA = "fnreader.ebook.v1"
VERSION = "1.0.0"


class EbookError(Exception):
    """带错误码的解析异常，code 会原样回传给服务端"""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code or "error"


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

DEFAULT_CONFIG = {
    "server": "http://127.0.0.1:1123",
    "token": "",
    "deviceId": "tre-py-1",
    "name": "TRE Python 代理",
    "model": "python/%d.%d" % (sys.version_info[0], sys.version_info[1]),
    "limit": 2,
    "wait": 20,
    "partMaxBytes": 2 * 1024 * 1024,
    "wholeMdMaxBytes": 4 * 1024 * 1024,
    "tempDirs": [],
    "once": False,
    "debug": False,
}


def load_config(path: Optional[str]) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if path:
        with open(path, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    for key, env in (("server", "TRE_SERVER"), ("token", "TRE_TOKEN"), ("deviceId", "TRE_DEVICE_ID")):
        if os.environ.get(env):
            cfg[key] = os.environ[env]
    cfg["server"] = str(cfg["server"]).rstrip("/")
    return cfg


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

class Api:
    def __init__(self, server: str, token: str, device_id: str, wait: int = 20):
        self.server = server.rstrip("/")
        self.token = token
        self.device_id = device_id
        self.wait = wait

    def _headers(self, extra: Optional[dict] = None) -> dict:
        h = {"X-Api-Token": self.token, "X-Device-Id": self.device_id,
             "User-Agent": "tre-proxy-py/" + VERSION}
        if extra:
            h.update(extra)
        return h

    def get_json(self, path: str, params: Optional[dict] = None, timeout: int = 40):
        url = self.server + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers=self._headers())
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def post_json(self, path: str, body: dict, params: Optional[dict] = None,
                  gzip_body: bool = False, timeout: int = 30):
        url = self.server + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if gzip_body and len(data) > 64 * 1024:
            data = gzip.compress(data)
            headers["Content-Encoding"] = "gzip"
        req = urllib.request.Request(url, data=data, headers=self._headers(headers), method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8")[:200]
            except Exception:
                pass
            raise EbookError("http-%d" % e.code, detail or str(e))

    def download(self, file_url: str, dest: Path, token: str = "") -> Path:
        url = file_url if file_url.startswith("http") else self.server + file_url
        tok = token or self.token
        offset = dest.stat().st_size if dest.exists() else 0
        headers = {"X-Api-Token": tok}
        if offset:
            headers["Range"] = "bytes=%d-" % offset
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=60) as r:
            status = getattr(r, "status", 200)
            mode = "ab" if status == 206 and offset else "wb"
            dest.parent.mkdir(parents=True, exist_ok=True)
            with open(dest, mode) as f:
                while True:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
        return dest

    def pending(self) -> List[dict]:
        params = {
            "id": self.device_id,
            "name": self.device_id,
            "model": "tre-proxy-py",
            "ver": VERSION,
            "cores": str(os.cpu_count() or 1),
            "mem": "0",
            "inflight": "1",
            "supports": "ebook-parse,ebook",
            "wait": str(self.wait),
            "limit": "3",
        }
        data = self.get_json("/api/m/remote/pending", params, timeout=self.wait + 15)
        return data.get("jobs") or []

    def received_parts(self, sha1: str) -> List[int]:
        try:
            data = self.get_json("/api/m/ebook/parts", {"sha1": sha1})
        except Exception:
            return []
        parts = data.get("parts") if isinstance(data, dict) else None
        return [int(x) for x in parts] if isinstance(parts, list) else []

    def upload_part(self, sha1: str, seq: int, total: int, payload: dict) -> dict:
        return self.post_json("/api/m/ebook/part", payload,
                              {"sha1": sha1, "seq": seq, "total": total}, gzip_body=True)

    def submit(self, job_id: str, ok: bool, data: Optional[dict] = None, error: str = ""):
        body = {"id": job_id, "ok": ok, "deviceId": self.device_id}
        if ok:
            body["data"] = data or {}
        else:
            body["error"] = error or "failed"
        return self.post_json("/api/m/remote/result", body)


# ---------------------------------------------------------------------------
# 通用：章节 / 段落
# ---------------------------------------------------------------------------

@dataclass
class Block:
    k: str
    t: str


@dataclass
class Chapter:
    title: str
    blocks: List[Block] = field(default_factory=list)
    level: int = 1


def clean_text(s: str) -> str:
    s = s.replace("\u200b", "").replace("\ufeff", "")
    s = re.sub(r"[ \t\u00a0]+", " ", s)
    return s.strip()


def blocks_to_md(blocks: List[Block]) -> str:
    out = []
    for b in blocks:
        if b.k == "hr":
            out.append("---")
        elif b.k == "img":
            alt = b.t.replace("]", "")
            out.append("![%s]()" % alt if alt else "![]()")
        elif b.k == "quote":
            out.append("> " + b.t)
        elif b.k == "pre":
            out.append("```\n" + b.t + "\n```")
        elif re.fullmatch(r"h[1-6]", b.k) and b.t:
            out.append("### " + b.t)
        elif b.t:
            out.append(b.t)
    return "\n\n".join(out)


def chapter_to_md(ch: Chapter) -> str:
    return blocks_to_md(ch.blocks)


def html_to_blocks(html_text: str) -> List[Block]:
    """HTML → 段落块；够用就好，不追求完整 DOM"""
    class Collector(html.parser.HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.blocks: List[Block] = []
            self.buf: List[str] = []
            self.cur = "p"
            self.skip = 0

        def flush(self):
            text = clean_text("".join(self.buf))
            self.buf = []
            if text:
                self.blocks.append(Block(self.cur, text))
            self.cur = "p"

        def handle_starttag(self, tag, attrs):
            if tag in ("script", "style", "head"):
                self.skip += 1
                return
            if re.fullmatch(r"h[1-6]", tag):
                self.flush()
                self.cur = "h" + tag[1]
            elif tag in ("p", "div", "section", "article", "li", "tr", "dd", "dt", "figcaption"):
                self.flush()
            elif tag == "blockquote":
                self.flush()
                self.cur = "quote"
            elif tag in ("pre",):
                self.flush()
                self.cur = "pre"
            elif tag == "br":
                self.buf.append("\n")

        def handle_endtag(self, tag):
            if tag in ("script", "style", "head"):
                self.skip = max(0, self.skip - 1)
                return
            if tag in ("p", "div", "section", "article", "li", "tr", "dd", "dt", "figcaption",
                       "blockquote", "pre") or re.fullmatch(r"h[1-6]", tag):
                self.flush()

        def handle_data(self, data):
            if not self.skip:
                self.buf.append(data)

    c = Collector()
    c.feed(html_text)
    c.flush()
    # 超长段落按句号切，避免单段过大
    out: List[Block] = []
    for b in c.blocks:
        if len(b.t) <= 4000:
            out.append(b)
        else:
            for piece in re.split(r"(?<=[。！？!?])", b.t):
                piece = piece.strip()
                if piece:
                    out.append(Block(b.k, piece))
    return out


def split_long_text_blocks(text: str, max_len: int = 4000) -> List[Block]:
    out = []
    for line in re.split(r"\n{2,}", text.replace("\r\n", "\n").replace("\r", "\n")):
        t = clean_text(line)
        if not t:
            continue
        if len(t) <= max_len:
            out.append(Block("p", t))
        else:
            for piece in re.split(r"(?<=[。！？!?])", t):
                piece = piece.strip()
                if piece:
                    out.append(Block("p", piece))
    return out


# ---------------------------------------------------------------------------
# EPUB
# ---------------------------------------------------------------------------

def _strip_tags(s: str) -> str:
    return clean_text(re.sub(r"<[^>]+>", "", s))


def parse_epub(path: Path, name: str) -> Tuple[dict, List[Chapter]]:
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise EbookError("corrupt", "不是有效的 EPUB")
    with zf:
        names = set(zf.namelist())
        container = "META-INF/container.xml"
        if container not in names:
            raise EbookError("corrupt", "EPUB 缺少 container.xml")
        xml = zf.read(container).decode("utf-8", "ignore")
        m = re.search(r'full-path="([^"]+)"', xml)
        if not m:
            raise EbookError("corrupt", "container.xml 里没有 rootfile")
        opf_path = m.group(1).replace("\\", "/")
        opf_dir = os.path.dirname(opf_path)
        opf = zf.read(opf_path).decode("utf-8", "ignore")

        meta = {"title": name, "author": ""}
        t = re.search(r"<dc:title[^>]*>([^<]+)</dc:title>", opf)
        if t:
            meta["title"] = clean_text(_strip_tags(t.group(1))[:120])
        a = re.search(r"<dc:creator[^>]*>([^<]+)</dc:creator>", opf)
        if a:
            meta["author"] = clean_text(_strip_tags(a.group(1))[:120])

        # manifest：id → (href, media-type, properties)
        manifest: Dict[str, Tuple[str, str, str]] = {}
        for item in re.finditer(r"<item\b[^>]*>", opf):
            tag = item.group(0)
            iid = re.search(r'id="([^"]+)"', tag)
            href = re.search(r'href="([^"]+)"', tag)
            mtype = re.search(r'media-type="([^"]+)"', tag)
            props = re.search(r'properties="([^"]+)"', tag)
            if iid and href:
                manifest[iid.group(1)] = (href.group(1), mtype.group(1) if mtype else "",
                                         props.group(1) if props else "")

        # spine 顺序
        spine: List[str] = []
        for ref in re.finditer(r"<itemref\b[^>]*>", opf):
            rid = re.search(r'idref="([^"]+)"', ref.group(0))
            if rid and rid.group(1) in manifest:
                spine.append(rid.group(1))
        if not spine:
            raise EbookError("corrupt", "EPUB spine 为空")

        def join(base: str, href: str) -> str:
            href = urllib.parse.unquote(href)
            p = os.path.normpath(os.path.join(base, href)).replace("\\", "/")
            return p.lstrip("./")

        # 目录标题：nav 优先，NCX 兜底
        titles: List[str] = []
        nav_id = next((i for i, v in manifest.items() if "nav" in v[2].split()), None)
        if nav_id:
            nav_path = join(opf_dir, manifest[nav_id][0])
            if nav_path in names:
                nav_html = zf.read(nav_path).decode("utf-8", "ignore")
                for mm in re.finditer(r"<a\b[^>]*>(.*?)</a>", nav_html, re.S):
                    label = clean_text(_strip_tags(mm.group(1)))
                    if label:
                        titles.append(label)
        if not titles:
            ncx_id = next((i for i, v in manifest.items() if "ncx" in v[1]), None)
            if ncx_id:
                ncx_path = join(opf_dir, manifest[ncx_id][0])
                if ncx_path in names:
                    ncx = zf.read(ncx_path).decode("utf-8", "ignore")
                    for mm in re.finditer(r"<navLabel>(.*?)</navLabel>", ncx, re.S):
                        label = clean_text(_strip_tags(mm.group(1)))
                        if label:
                            titles.append(label)

        chapters: List[Chapter] = []
        for idx, iid in enumerate(spine):
            href, mtype, _ = manifest[iid]
            if mtype and "html" not in mtype and "xml" not in mtype:
                continue
            p = join(opf_dir, href)
            if p not in names:
                continue
            try:
                body = zf.read(p).decode("utf-8", "ignore")
            except Exception:
                continue
            blocks = html_to_blocks(body)
            if not blocks:
                continue
            title = titles[idx] if idx < len(titles) else ""
            if not title:
                for b in blocks:
                    if re.fullmatch(r"h[1-3]", b.k):
                        title = b.t
                        break
            chapters.append(Chapter(title or ("第 %d 章" % (len(chapters) + 1)), blocks))

        if not chapters:
            raise EbookError("corrupt", "EPUB 正文为空")
        chars = sum(len(b.t) for ch in chapters for b in ch.blocks)
        meta.setdefault("chapters", len(chapters))
        return meta, chapters


# ---------------------------------------------------------------------------
# MOBI / PRC（MOBI6，PalmDOC）
# ---------------------------------------------------------------------------

def _palmdoc_decode(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        c = data[i]
        i += 1
        if 0x01 <= c <= 0x08:
            out.extend(data[i:i + c])
            i += c
        elif c <= 0x7F:
            out.append(c)
        elif 0xC0 <= c <= 0xFF:
            out.append(0x20)
            out.append(c ^ 0x80)
        else:
            if i + 1 >= n:
                break
            v = (c << 8) | data[i]
            i += 1
            distance = (v >> 5) & 0x7FF
            length = (v & 0x1F) + 3
            if distance == 0 or distance > len(out):
                continue
            start = len(out) - distance
            for k in range(length):
                out.append(out[start + k])
    return bytes(out)


def parse_mobi(path: Path, name: str) -> Tuple[dict, List[Chapter]]:
    raw = path.read_bytes()
    if len(raw) < 100 or raw[:8] != b"BOOKMOBI":
        # 有些 .prc 头不同，继续按 PalmDB 试
        if raw[60:68] not in (b"BOOKMOBI", b"TEXtREAd"):
            raise EbookError("unsupported", "不是 MOBI/PRC 文件")
    num_records = struct.unpack(">H", raw[76:78])[0]
    rec_offsets = []
    table_at = 78
    for i in range(num_records):
        off = struct.unpack(">I", raw[table_at:table_at + 4])[0]
        rec_offsets.append(off)
        table_at += 8

    def rec(i: int) -> bytes:
        start = rec_offsets[i]
        end = rec_offsets[i + 1] if i + 1 < len(rec_offsets) else len(raw)
        return raw[start:end]

    rec0 = rec(0)
    if len(rec0) < 24:
        raise EbookError("corrupt", "MOBI 记录头过短")
    compression = struct.unpack(">H", rec0[0:2])[0]
    text_length = struct.unpack(">I", rec0[4:8])[0]
    encoding = struct.unpack(">H", rec0[12:14])[0]
    mobi_at = rec0.find(b"MOBI")
    if mobi_at < 0:
        raise EbookError("unsupported", "缺少 MOBI 标识")
    mobi_len = struct.unpack(">I", rec0[mobi_at + 4:mobi_at + 8])[0]
    version = struct.unpack(">I", rec0[mobi_at + 20:mobi_at + 24])[0] if mobi_at + 24 <= len(rec0) else 0
    if version >= 8:
        raise EbookError("kf8-unsupported", "KF8/AZW3 结构，转 EPUB 后再解析")

    meta = {"title": name, "author": ""}
    exth_at = rec0.find(b"EXTH")
    if exth_at > 0:
        try:
            count = struct.unpack(">I", rec0[exth_at + 8:exth_at + 12])[0]
            p = exth_at + 12
            for _ in range(count):
                rtype, rlen = struct.unpack(">II", rec0[p:p + 8])
                payload = rec0[p + 8:p + rlen]
                if rtype == 100 and payload:
                    meta["author"] = clean_text(payload.decode("utf-8", "ignore"))[:120]
                elif rtype == 503 and payload:
                    meta["title"] = clean_text(payload.decode("utf-8", "ignore"))[:120]
                p += rlen
        except Exception:
            pass

    records = [rec(i) for i in range(1, num_records)]
    if compression == 2:
        text = b"".join(_palmdoc_decode(r) for r in records)
    elif compression == 1:
        text = b"".join(records)
    else:
        raise EbookError("unsupported", "未知 MOBI 压缩方式 %d" % compression)
    text = text[:text_length] if text_length > 0 else text
    charset = "utf-8" if encoding in (65001, 0) else ("gb18030" if encoding == 936 else "cp1252")
    try:
        html_text = text.decode(charset, "ignore")
    except Exception:
        html_text = text.decode("utf-8", "ignore")

    blocks = html_to_blocks(html_text)
    if not blocks:
        raise EbookError("corrupt", "MOBI 正文为空")
    chapters = [Chapter(meta.get("title") or name, blocks)]
    chars = sum(len(b.t) for b in blocks)
    return meta, chapters


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------

def _pdf_text_via_pypdf(path: Path) -> List[Tuple[int, str]]:
    import pypdf  # noqa: F401  (缺库时抛 ImportError，由上层兜底)

    pages = []
    reader = pypdf.PdfReader(str(path))
    for i, page in enumerate(reader.pages):
        try:
            pages.append((i + 1, page.extract_text() or ""))
        except Exception:
            pages.append((i + 1, ""))
    return pages


def _pdf_text_via_cli(path: Path) -> List[Tuple[int, str]]:
    for cmd in (
        ["pdftotext", "-layout", "-enc", "UTF-8", str(path), "-"],
        ["gs", "-q", "-dNOPAUSE", "-dBATCH", "-sDEVICE=txtwrite", "-sOutputFile=-", str(path)],
        ["gswin64c", "-q", "-dNOPAUSE", "-dBATCH", "-sDEVICE=txtwrite", "-sOutputFile=-", str(path)],
    ):
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=600)
            if r.returncode == 0 and r.stdout:
                text = r.stdout.decode("utf-8", "ignore")
                return [(1, text)]
        except (FileNotFoundError, subprocess.TimeoutExpired):
            continue
    raise EbookError("no-text-layer", "没有 pypdf/pdftotext/gs，PDF 无法抽文本层")


def parse_pdf(path: Path, name: str, pages_per_chapter: int = 8) -> Tuple[dict, List[Chapter]]:
    try:
        pages = _pdf_text_via_pypdf(path)
    except ImportError:
        pages = _pdf_text_via_cli(path)
    except Exception as e:
        raise EbookError("corrupt", "PDF 打不开：%s" % e)

    meta_title = name
    chapters: List[Chapter] = []
    real = 0
    for start in range(0, len(pages), pages_per_chapter):
        group = pages[start:start + pages_per_chapter]
        text = "\n".join(t for _, t in group)
        blocks = split_long_text_blocks(text)
        real += sum(1 for b in blocks if len(b.t) > 20)
        title = name if len(pages) <= pages_per_chapter else "第 %d–%d 页" % (group[0][0], group[-1][0])
        chapters.append(Chapter(title, blocks or [Block("p", "（本页无文本层，可能是扫描件）")]))

    if real == 0:
        raise EbookError("no-text-layer", "PDF 无文本层，请先 OCR")
    chars = sum(len(b.t) for ch in chapters for b in ch.blocks)
    return {"title": meta_title, "author": ""}, chapters


# ---------------------------------------------------------------------------
# TXT / MD
# ---------------------------------------------------------------------------

TXT_HEADING_RE = re.compile(r"^第[0-9一二三四五六七八九十百千零〇两]{1,8}[章回节卷篇][\s:：、.．\-]*.+")


def decode_bytes(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "big5", "utf-16"):
        try:
            text = data.decode(enc)
            if enc in ("utf-8-sig", "utf-8") and "\ufffd" in text and len(text) > 8:
                continue
            return text
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "ignore")


def parse_txt(path: Path, name: str) -> Tuple[dict, List[Chapter]]:
    text = decode_bytes(path.read_bytes()).replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        raise EbookError("corrupt", "TXT 是空文件")
    chapters: List[Chapter] = []
    title = name or "正文"
    blocks: List[Block] = []

    def flush():
        nonlocal blocks
        if blocks:
            chapters.append(Chapter(title, blocks))
            blocks = []

    for raw in text.split("\n"):
        line = raw.strip()
        if not line:
            continue
        if len(line) <= 40 and TXT_HEADING_RE.match(line):
            flush()
            title = line
        else:
            blocks.append(Block("p", line))
    flush()
    if not chapters:
        raise EbookError("corrupt", "TXT 解析不出任何章节")
    chars = sum(len(b.t) for ch in chapters for b in ch.blocks)
    return {"title": name, "author": ""}, chapters


def parse_markdown(path: Path, name: str) -> Tuple[dict, List[Chapter]]:
    text = decode_bytes(path.read_bytes()).replace("\r\n", "\n")
    if not text.strip():
        raise EbookError("corrupt", "MD 是空文件")
    chapters: List[Chapter] = []
    title = name or "正文"
    blocks: List[Block] = []
    in_fence = False

    def flush():
        nonlocal blocks
        if blocks:
            chapters.append(Chapter(title, blocks))
            blocks = []

    for raw in text.split("\n"):
        if raw.strip().startswith("```"):
            in_fence = not in_fence
        h12 = None if in_fence else re.match(r"^(#{1,2})\s+(.*)$", raw)
        if h12:
            flush()
            title = clean_text(h12.group(2)) or title
            continue
        t = raw.strip()
        if not t:
            continue
        if t in ("---", "***", "___"):
            blocks.append(Block("hr", ""))
        elif t.startswith(">"):
            blocks.append(Block("quote", t[1:].strip()))
        else:
            m3 = re.match(r"^(#{3,6})\s+(.*)$", t)
            if m3 and not in_fence:
                blocks.append(Block("h" + str(len(m3.group(1))), clean_text(m3.group(2))))
            else:
                blocks.append(Block("p", clean_text(t)))
    flush()
    if not chapters:
        raise EbookError("corrupt", "MD 解析不出任何章节")
    chars = sum(len(b.t) for ch in chapters for b in ch.blocks)
    return {"title": name, "author": ""}, chapters


def parse_book(path: Path, fmt: str, name: str) -> Tuple[dict, List[Chapter]]:
    fmt = (fmt or "").lower()
    if fmt == "epub":
        return parse_epub(path, name)
    if fmt in ("mobi", "azw", "prc"):
        return parse_mobi(path, name)
    if fmt == "pdf":
        return parse_pdf(path, name)
    if fmt == "txt":
        return parse_txt(path, name)
    if fmt in ("md", "markdown"):
        return parse_markdown(path, name)
    raise EbookError("unsupported", "不支持格式 %s" % fmt)


# ---------------------------------------------------------------------------
# 分片构造
# ---------------------------------------------------------------------------

def build_part0(sha1: str, fmt: str, name: str, meta: dict, chapters: List[Chapter], total: int) -> dict:
    toc = []
    for i, ch in enumerate(chapters):
        toc.append({"id": "ch%04d" % (i + 1), "title": ch.title or ("第 %d 章" % (i + 1)),
                    "level": max(1, min(6, ch.level)), "index": i})
    return {
        "schema": SCHEMA, "sha1": sha1, "format": fmt, "name": name,
        "meta": meta, "toc": toc,
        "output": "md",
        "stats": {"chapters": len(chapters),
                  "chars": sum(len(b.t) for ch in chapters for b in ch.blocks),
                  "parts": total},
    }


def build_parts(sha1: str, fmt: str, name: str, meta: dict, chapters: List[Chapter],
                part_max_bytes: int = 2 * 1024 * 1024, max_chapters: int = 50) -> List[dict]:
    groups: List[List[dict]] = []
    cur: List[dict] = []
    cur_bytes = 0
    for i, ch in enumerate(chapters):
        obj = {"index": i, "md": chapter_to_md(ch)}
        size = len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))
        if cur and (len(cur) >= max_chapters or cur_bytes + size > part_max_bytes):
            groups.append(cur)
            cur, cur_bytes = [], 0
        cur.append(obj)
        cur_bytes += size
    if cur:
        groups.append(cur)

    total = 1 + len(groups)
    parts = [build_part0(sha1, fmt, name, meta, chapters, total)]
    for gi, group in enumerate(groups):
        parts.append({"schema": SCHEMA, "sha1": sha1, "seq": gi + 1, "total": total, "chapters": group})
    return parts


def build_whole_md(sha1: str, fmt: str, name: str, meta: dict, chapters: List[Chapter]) -> dict:
    head = "# " + (meta.get("title") or name) + "\n\n"
    if meta.get("author"):
        head += "> 作者：" + meta["author"] + "\n\n"
    body = "\n\n".join("## " + (ch.title or "正文") + "\n\n" + chapter_to_md(ch) for ch in chapters)
    return {"schema": SCHEMA, "sha1": sha1, "format": fmt, "name": name,
            "meta": meta, "output": "md", "md": head + body}


# ---------------------------------------------------------------------------
# 任务处理
# ---------------------------------------------------------------------------

def ext_for(fmt: str) -> str:
    return {"mobi": ".mobi", "epub": ".epub", "pdf": ".pdf", "txt": ".txt",
            "md": ".md", "markdown": ".md"}.get((fmt or "").lower(), "." + (fmt or "bin"))


def work_dir(cfg: dict) -> Path:
    dirs = cfg.get("tempDirs") or []
    for d in dirs:
        p = Path(d)
        if p.exists() and os.access(str(p), os.W_OK):
            return p
    return Path(tempfile.gettempdir())


def handle_job(api: Api, cfg: dict, job: dict) -> dict:
    payload = job.get("payload") or {}
    sha1 = str(payload.get("sha1") or "").lower()
    fmt = str(payload.get("format") or "")
    name = str(payload.get("name") or "") or sha1[:8]
    if not re.fullmatch(r"[0-9a-f]{40}", sha1 or ""):
        raise EbookError("sha1", "任务 sha1 不合法")

    print("[job %s] %s (%s) %.1fMB" % (job.get("id"), name, fmt, (payload.get("size") or 0) / 1048576))
    dest = work_dir(cfg) / ("tre-" + sha1 + ext_for(fmt))
    try:
        api.download(payload.get("fileUrl") or ("/api/m/ebook/file/" + sha1), dest,
                     payload.get("token") or "")
        meta, chapters = parse_book(dest, fmt, name)
        if not chapters:
            raise EbookError("corrupt", "解析不出章节")

        # 断点：已收分片跳过
        already = set(api.received_parts(sha1))
        whole = (cfg.get("wholeMdMaxBytes") or 4 * 1024 * 1024)
        md_text_bytes = sum(len(chapter_to_md(ch).encode("utf-8")) for ch in chapters)
        if md_text_bytes <= whole and not already:
            body = build_whole_md(sha1, fmt, name, meta, chapters)
            api.upload_part(sha1, 0, 1, body)
            print("  整本 MD 单次回传，%d 章 / %.1fKB" % (len(chapters), md_text_bytes / 1024))
            return {"chapters": len(chapters), "parts": 1,
                    "chars": sum(len(b.t) for ch in chapters for b in ch.blocks)}

        parts = build_parts(sha1, fmt, name, meta, chapters, cfg.get("partMaxBytes") or 2 * 1024 * 1024)
        total = len(parts)
        for seq, body in enumerate(parts):
            if seq in already:
                continue
            api.upload_part(sha1, seq, total, body)
            print("  part %d/%d 已上传 %.1fKB" % (seq, total - 1,
                                                 len(json.dumps(body, ensure_ascii=False).encode("utf-8")) / 1024))
        return {"chapters": len(chapters), "parts": total,
                "chars": sum(len(b.t) for ch in chapters for b in ch.blocks)}
    finally:
        try:
            dest.unlink()
        except OSError:
            pass


def run(cfg: dict) -> int:
    api = Api(cfg["server"], cfg["token"], cfg["deviceId"], int(cfg.get("wait") or 20))
    print("TRE Python 代理启动：%s device=%s" % (cfg["server"], cfg["deviceId"]))
    idle = 0
    while True:
        try:
            jobs = api.pending()
            if not jobs:
                idle += 1
                if idle % 3 == 1:
                    print("等待任务…（%s）" % time.strftime("%H:%M:%S"))
                continue
            idle = 0
            for job in jobs:
                if job.get("type") != "ebook-parse":
                    api.submit(job.get("id"), False, error="unsupported-type")
                    continue
                try:
                    data = handle_job(api, cfg, job)
                    api.submit(job["id"], True, data=data)
                except EbookError as e:
                    print("  失败 %s: %s" % (e.code, e))
                    api.submit(job.get("id"), False, error=e.code)
                except (urllib.error.URLError, socket.timeout, OSError) as e:
                    print("  网络/IO 失败：%s" % e)
                    api.submit(job.get("id"), False, error="network")
                except Exception as e:  # 兜底，别让单本拖死进程
                    print("  未捕获异常：%r" % e)
                    api.submit(job.get("id"), False, error="error")
            if cfg.get("once"):
                return 0
        except urllib.error.HTTPError as e:
            print("HTTP %s：%s" % (e.code, e.read()[:120]))
            time.sleep(3)
        except urllib.error.URLError as e:
            print("连不上服务端：%s（5 秒后重试）" % e.reason)
            time.sleep(5)
        except KeyboardInterrupt:
            print("收到 Ctrl+C，退出")
            return 0
        except Exception as e:
            print("主循环异常：%r（3 秒后重试）" % e)
            time.sleep(3)


# ---------------------------------------------------------------------------
# 自测
# ---------------------------------------------------------------------------

def _make_sample_epub(path: Path):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml",
                    '<?xml version="1.0"?><container><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>')
        zf.writestr("OEBPS/content.opf",
                    '<?xml version="1.0"?><package><metadata><dc:title>样本书</dc:title>'
                    '<dc:creator>测试作者</dc:creator></metadata><manifest>'
                    '<item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>'
                    '<item id="c2" href="c2.xhtml" media-type="application/xhtml+xml"/>'
                    '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
                    '</manifest><spine><itemref idref="c1"/><itemref idref="c2"/></spine></package>')
        zf.writestr("OEBPS/nav.xhtml", '<html><body><nav><ol>'
                    '<li><a href="c1.xhtml">第一章</a></li><li><a href="c2.xhtml">第二章</a></li></ol></nav></body></html>')
        zf.writestr("OEBPS/c1.xhtml", '<html><body><p>第一段正文。</p><blockquote>引文</blockquote></body></html>')
        zf.writestr("OEBPS/c2.xhtml", '<html><body><p>第二段正文。</p></body></html>')


def selftest() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tre-selftest-"))
    ok = 0

    def check(name, fn):
        nonlocal ok
        try:
            fn()
            ok += 1
            print("  ok  " + name)
        except Exception as e:
            print("  FAIL %s: %r" % (name, e))
            raise

    epub = tmp / "sample.epub"
    _make_sample_epub(epub)
    check("EPUB 解析出 2 章", lambda: (_ for _ in ()).throw(AssertionError())
          if len(parse_epub(epub, "样本")[1]) != 2 else None)
    meta, chapters = parse_epub(epub, "样本")
    assert meta["title"] == "样本书" and meta["author"] == "测试作者", meta
    check("EPUB 元数据取到标题/作者", lambda: None)

    txt = tmp / "sample.txt"
    txt.write_text("第一章 开始\n第一段。\n\n第二章 结束\n第二段。", encoding="utf-8")
    m2, ch2 = parse_txt(txt, "txt样本")
    check("TXT 按「第X章」分 2 章", lambda: None) if len(ch2) == 2 else (_ for _ in ()).throw(AssertionError(str(len(ch2))))

    md = tmp / "sample.md"
    md.write_text("# 第一章\n\n正文 A\n\n## 第二章\n\n正文 B", encoding="utf-8")
    m3, ch3 = parse_markdown(md, "md样本")
    assert len(ch3) == 2, len(ch3)
    check("MD 按 # / ## 分 2 章", lambda: None)

    sha1 = "a" * 40
    parts = build_parts(sha1, "epub", "样本", meta, chapters)
    assert parts[0]["toc"][0]["title"] == "第一章", parts[0]["toc"][0]
    assert "md" in parts[1]["chapters"][0], parts[1]
    check("build_parts 产出 part0 目录 + part1 chapters[].md", lambda: None)

    whole = build_whole_md(sha1, "epub", "样本", meta, chapters)
    assert whole["md"].startswith("# 样本书"), whole["md"][:20]
    check("build_whole_md 以书名开头", lambda: None)

    blocks = html_to_blocks("<h2>标题</h2><p>正文</p><blockquote>引</blockquote>")
    assert blocks[0].k == "h2" and blocks[1].t == "正文" and blocks[2].k == "quote", blocks
    check("HTML → 块：标题/段落/引用", lambda: None)

    print("\n自测通过 %d 项。临时目录：%s" % (ok, tmp))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="TRE 代理端（Python）")
    ap.add_argument("--config", help="配置文件路径（json）")
    ap.add_argument("--server", help="服务端地址，如 http://10.5.4.70:1123")
    ap.add_argument("--token", help="apiToken")
    ap.add_argument("--device", help="设备 id")
    ap.add_argument("--once", action="store_true", help="只跑一轮就退出")
    ap.add_argument("--selftest", action="store_true", help="本地解析自测，不联网")
    args = ap.parse_args(argv)

    if args.selftest:
        return selftest()

    cfg = load_config(args.config)
    if args.server:
        cfg["server"] = args.server
    if args.token:
        cfg["token"] = args.token
    if args.device:
        cfg["deviceId"] = args.device
    if args.once:
        cfg["once"] = True
    if not cfg.get("token"):
        print("缺少 token：--token 或配置文件 / TRE_TOKEN", file=sys.stderr)
        return 2
    return run(cfg)


if __name__ == "__main__":
    sys.exit(main())
