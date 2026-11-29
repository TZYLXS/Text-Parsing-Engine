#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TRE 解析客户端端到端测试（标准库 unittest）

起一个假服务端（提供 /file、/parts、/part），再起 tre_client 的 HTTP 服务，
下发一本 EPUB，断言客户端把 part0 与正文分片回传回来。

跑法：python client/test_client.py
"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "proxy"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import tre_proxy  # noqa: E402
import tre_client  # noqa: E402

TOKEN = "test-token"
SHA = "c" * 40


class FakeServer:
    def __init__(self):
        self.epub = tempfile.mktemp(suffix=".epub")
        tre_proxy._make_sample_epub(Path(self.epub))
        self.parts = {}
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                u = urlparse(self.path)
                if u.path.startswith("/api/m/ebook/file/"):
                    data = Path(outer.epub).read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if u.path == "/api/m/ebook/parts":
                    return self._json(200, {"parts": sorted(outer.parts.keys())})
                return self._json(404, {"error": "nf"})

            def do_POST(self):
                u = urlparse(self.path)
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                if u.path == "/api/m/ebook/part":
                    q = parse_qs(u.query)
                    seq = int(q.get("seq", ["0"])[0])
                    outer.parts[seq] = body
                    return self._json(200, {"ok": True, "received": sorted(outer.parts.keys())})
                return self._json(404, {"error": "nf"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()


class ClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["TRE_CLIENT_TMP"] = tempfile.mkdtemp(prefix="tre-client-e2e-")
        cls.srv = FakeServer()
        base = "http://127.0.0.1:%d" % cls.srv.port
        cls.api = tre_proxy.Api(base, TOKEN, "test-client")
        cls.client_port = 17811
        threading.Thread(
            target=tre_client.serve,
            args=(cls.api, "127.0.0.1", cls.client_port, TOKEN, False),
            daemon=True,
        ).start()
        time.sleep(0.6)

    @classmethod
    def tearDownClass(cls):
        cls.srv.close()

    def _post(self, path, body):
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.client_port, path),
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "X-Api-Token": TOKEN},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())

    def _get(self, path):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.client_port, path),
                                     headers={"X-Api-Token": TOKEN})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())

    def test_01_health(self):
        h = self._get("/health")
        self.assertTrue(h["ok"])
        self.assertIn("epub", h["formats"])
        self.assertEqual(h["output"], "md")

    def test_02_parse_and_callback(self):
        r = self._post("/parse", {
            "sha1": SHA, "name": "端到端书", "format": "epub",
            "fileUrl": "/api/m/ebook/file/" + SHA,
            "serviceBase": "http://127.0.0.1:%d" % self.srv.port,
            "token": TOKEN, "output": "md",
        })
        self.assertEqual(r.get("sha1"), SHA)

        deadline = time.time() + 20
        while time.time() < deadline:
            st = self._get("/status?sha1=" + SHA)
            if st.get("state") in ("done", "failed"):
                break
            time.sleep(0.2)
        self.assertEqual(st.get("state"), "done", st)

        self.assertIn(0, self.srv.parts, "应收到 part0")
        p0 = self.srv.parts[0]
        self.assertEqual(p0["schema"], "fnreader.ebook.v1")
        self.assertEqual(p0["output"], "md")
        if "md" in p0:
            # 小书走整本 MD：由服务端自己切章
            self.assertIn("## 第一章", p0["md"])
        else:
            # 大书走分片：part0 带 toc，正文在后续片
            self.assertEqual(len(p0["toc"]), 2, "EPUB 应切出 2 章")
            self.assertIn(1, self.srv.parts, "应收到正文分片")
            self.assertIn("md", self.srv.parts[1]["chapters"][0])
        self.assertEqual(st.get("chapters"), 2)

    def test_03_bad_token(self):
        req = urllib.request.Request(
            "http://127.0.0.1:%d/parse" % self.client_port,
            data=b'{"sha1":"%s","format":"epub"}' % SHA.encode(),
            headers={"Content-Type": "application/json", "X-Api-Token": "wrong"},
            method="POST",
        )
        try:
            urllib.request.urlopen(req, timeout=10)
            self.fail("错误 token 不应被接受")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 401)


if __name__ == "__main__":
    unittest.main(verbosity=2)
