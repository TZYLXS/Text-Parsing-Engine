#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TRE 解析客户端（独立模块）

从服务端解绑出来的解析能力：EPUB / MOBI / PDF / TXT / MD → 章节 Markdown。
对外提供两个方向：

  服务端 → 本客户端   POST /parse       下发一本（sha1/format/name/fileUrl/token）
                     GET  /health      能力与版本
                     GET  /status      单本状态
  本客户端 → 服务端   POST /api/m/ebook/part   回传 part0（目录）与正文分片 chapters[].md

解析器直接复用 proxy/tre_proxy.py，不再有第二套实现。

用法：
  python tre_client.py --service http://10.5.4.70:1123 --token xxx --port 7801
  python tre_client.py --service http://127.0.0.1:1123 --token xxx --once-parse <本地文件>
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, Optional
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "proxy"))

from tre_proxy import (  # noqa: E402
    Api,
    EbookError,
    build_parts,
    build_whole_md,
    chapter_to_md,
    ext_for,
    parse_book,
)

VERSION = "1.0.0"

STATES: Dict[str, dict] = {}
LOCK = threading.Lock()


def set_state(sha1: str, **kw):
    with LOCK:
        cur = STATES.get(sha1, {})
        cur.update(kw)
        cur["at"] = int(time.time())
        STATES[sha1] = cur


def work_dir() -> Path:
    d = os.environ.get("TRE_CLIENT_TMP") or os.path.join(
        os.environ.get("TEMP") or os.environ.get("TMP") or "/tmp", "tre-client"
    )
    Path(d).mkdir(parents=True, exist_ok=True)
    return Path(d)


class Job:
    """一本的解析任务：下载 → 解析 → 分片回传"""

    def __init__(self, server: Api, body: dict, log=print):
        self.api = server
        self.body = body
        self.log = log

    def run(self):
        body = self.body
        sha1 = str(body.get("sha1") or "").lower()
        fmt = str(body.get("format") or "")
        name = str(body.get("name") or "") or sha1[:8]
        if not re.fullmatch(r"[0-9a-f]{40}", sha1 or ""):
            raise EbookError("sha1", "sha1 不合法")
        set_state(sha1, state="running", error="", format=fmt, name=name)
        dest = work_dir() / ("job-" + sha1 + ext_for(fmt))
        try:
            file_url = body.get("fileUrl") or ("/api/m/ebook/file/" + sha1)
            token = body.get("token") or ""
            self.api.download(file_url, dest, token)
            meta, chapters = parse_book(dest, fmt, name)
            if not chapters:
                raise EbookError("corrupt", "解析不出章节")

            md_bytes = sum(len(chapter_to_md(ch).encode("utf-8")) for ch in chapters)
            # 小书整本一次，大书按章分片（服务端两套都收）
            if md_bytes <= 4 * 1024 * 1024:
                whole = build_whole_md(sha1, fmt, name, meta, chapters)
                self.api.upload_part(sha1, 0, 1, whole)
                parts = 1
            else:
                parts_list = build_parts(sha1, fmt, name, meta, chapters, 2 * 1024 * 1024)
                parts = len(parts_list)
                already = set(self.api.received_parts(sha1))
                for seq, part in enumerate(parts_list):
                    if seq in already:
                        continue
                    self.api.upload_part(sha1, seq, parts, part)

            chars = sum(len(b.t) for ch in chapters for b in ch.blocks)
            set_state(sha1, state="done", chapters=len(chapters), parts=parts, chars=chars)
            self.log("[done] %s %s 章=%d 片=%d %dB" % (name, fmt, len(chapters), parts, md_bytes))
            return {"ok": True, "chapters": len(chapters), "parts": parts, "chars": chars}
        except EbookError as e:
            set_state(sha1, state="failed", error=e.code, message=str(e))
            self.log("[fail] %s %s: %s %s" % (name, fmt, e.code, e))
            raise
        except Exception as e:  # noqa: BLE001
            set_state(sha1, state="failed", error="error", message=str(e))
            self.log("[fail] %s %s: %r" % (name, fmt, e))
            traceback.print_exc()
            raise
        finally:
            try:
                dest.unlink()
            except OSError:
                pass


class Handler(BaseHTTPRequestHandler):
    server_version = "tre-client/" + VERSION
    service: Api = None  # 由 main 注入
    token_required: str = ""
    verbose: bool = True

    def _send(self, code: int, obj: dict):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _auth_ok(self) -> bool:
        if not self.token_required:
            return True
        given = self.headers.get("X-Api-Token") or ""
        return given == self.token_required

    def _read_json(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 64 * 1024 * 1024:
            return {}
        raw = self.rfile.read(n)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def log_message(self, fmt, *args):  # 关掉默认访问日志，用 :verbose 控制
        if self.verbose:
            sys.stderr.write("[client] %s %s\n" % (self.address_string(), fmt % args))

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/health":
            return self._send(200, {
                "ok": True, "version": VERSION,
                "python": sys.version.split()[0],
                "formats": ["epub", "mobi", "azw", "prc", "pdf", "txt", "md"],
                "output": "md",
                "service": self.service.server if self.service else "",
            })
        if u.path == "/status":
            sha1 = (parse_qs(u.query).get("sha1") or [""])[0].lower()
            with LOCK:
                st = STATES.get(sha1)
            if not st:
                return self._send(404, {"ok": False, "error": "没有这个任务"})
            return self._send(200, {"ok": True, **st})
        return self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        u = urlparse(self.path)
        if u.path != "/parse":
            return self._send(404, {"ok": False, "error": "not found"})
        if not self._auth_ok():
            return self._send(401, {"ok": False, "error": "token 无效"})
        body = self._read_json()
        sha1 = str(body.get("sha1") or "").lower()
        if not re.fullmatch(r"[0-9a-f]{40}", sha1 or ""):
            return self._send(400, {"ok": False, "error": "sha1 不合法", "code": "sha1"})
        if not body.get("format"):
            return self._send(400, {"ok": False, "error": "缺少 format", "code": "format"})
        with LOCK:
            st = STATES.get(sha1)
        if st and st.get("state") == "running":
            return self._send(200, {"ok": True, "accepted": False, "reason": "running"})

        set_state(sha1, state="queued", error="", format=body.get("format"), name=body.get("name"))

        def worker():
            try:
                Job(self.service, body, log=print).run()
            except Exception:
                pass  # 状态已记录

        threading.Thread(target=worker, name="parse-" + sha1[:8], daemon=True).start()
        return self._send(202, {"ok": True, "accepted": True, "sha1": sha1, "async": True})


def serve(service: Api, host: str, port: int, token: str, verbose: bool) -> int:
    Handler.service = service
    Handler.token_required = token
    Handler.verbose = verbose
    httpd = ThreadingHTTPServer((host, port), Handler)
    print("TRE 解析客户端监听 http://%s:%d/parse  → 服务端 %s" % (host, port, service.server))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("收到 Ctrl+C，退出")
    finally:
        httpd.server_close()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="TRE 解析客户端（独立模块）")
    ap.add_argument("--service", default=os.environ.get("TRE_SERVICE") or "http://127.0.0.1:1123")
    ap.add_argument("--token", default=os.environ.get("TRE_TOKEN") or "")
    ap.add_argument("--device", default=os.environ.get("TRE_DEVICE_ID") or "tre-client-1")
    ap.add_argument("--host", default=os.environ.get("TRE_CLIENT_HOST") or "0.0.0.0")
    ap.add_argument("--port", type=int, default=int(os.environ.get("TRE_CLIENT_PORT") or 7801))
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    if not args.token:
        print("缺少 --token", file=sys.stderr)
        return 2
    service = Api(args.service, args.token, args.device)
    return serve(service, args.host, args.port, args.token, not args.quiet)


if __name__ == "__main__":
    sys.exit(main())
