# Text Parsing Engine

软总线（remote bus）文本解析引擎：把 EPUB / MOBI / PDF / TXT / MD 解析成统一的
`fnreader.ebook.v1` JSON，供阅读服务端直接渲染；EPUB / MOBI 可由在线安卓客户端代理解析，
客户端不在线时由服务端本地兜底。

本仓库是 [FnReader](https://github.com/TZYLXS/FnReader)（legado-web 服务端）与
[yuedu-pro](https://github.com/TZYLXS/yuedu-pro)（安卓客户端）中电子书解析部分的独立提取。

当前代码已对齐到 **FnReader 3.0.0 基线（`78231d1`，2026-11-22）**；上一次端到端验证是
FnReader 2.0.7 debug 服务端 + yuedu-pro 2.0.6（2026-11-15，NAS `/vol4` + MuMu Android 12L）。
本轮只做代码对齐，未重跑端到端。

## 能力

- 目录扫描：定时扫描配置目录，识别 `.epub` `.mobi` `.prc` `.azw` `.azw3` `.pdf` `.txt` `.md` `.markdown`。
- 任务派发：常见格式（EPUB / MOBI / PRC / AZW / PDF / TXT / MD）优先派给在线客户端，整本下发，客户端解码后回传。
- MD 通道：客户端把正文统一输出成 Markdown 回传（`chapters[].md` 或整本 `md`），服务端只做切章与渲染；
  老客户端的 `chapters[].paragraphs` 通道保持兼容，两条路可并存。
- 兜底：无在线客户端、客户端迟迟不开工、解析中掉线时，服务端本地解析。
- 渲染：服务端只读 JSON 输出目录与正文，不再碰原文件；另有整本 MD 导出供在线阅读/下载。
- 接口：`/api/content` 在 `paragraphs` 之外新增 `markdown` 字段（整章 Markdown），本地电子书、订阅源、书源抓取都带。
- 客户端解析：EPUB（EPUB2 NCX / EPUB3 nav）、MOBI6（PalmDOC 压缩、EXTH 元数据）、PDF 文本层（pdfbox-android）、TXT、MD。
- 目录先行：客户端可只回传 part0（`tocOnly:true`），正文按需由 `ebook-chapter` 任务补齐。
- PDF：文本层解析；中文 CID 字体导致乱码时，若系统装有 Ghostscript 会改用 `txtwrite` 重抽，
  仍失败则返回 `font-encoding`；分页图由 `pdfpages.js` 生成。
- TXT / MD：优先按章节规则智能分章（`txtrule.js` / `markdown.js`），识别不出才整本单章。
- 模式开关：`ebookMode = proxy | local | off`，另有 `treProxy` 控制是否派给 TRE 类代理。
- 代理名单：`clientProxyFormats` 指定哪些格式走手机（默认 EPUB/MOBI/PDF/TXT/MD），
  `clientProxyPdfMaxMB` 给 PDF 设体积上限（默认 20，超限回落服务端，0 表示不限）。
- 不支持：KF8/AZW3（客户端返回 `kf8-unsupported`）、图片二进制（v1 只保留占位）。

## 仓库结构

```
server/ebook/            服务端引擎（Node.js，仅额外依赖 legado-web 已有的 cheerio）
  store.js               登记表 + 书目录 + 章节/分片落盘
  html.js                HTML → 段落块（k/t）
  epub.js                EPUB 解析
  mobi.js                MOBI6 解析
  pdf.js                 PDF 文本层解析（含 Ghostscript 兜底）
  pdfpages.js            PDF 分页图片生成
  text.js                TXT 解析
  mdbook.js              客户端 MD 归一：mdToBlocks / mdBookToChapters / 整本 MD 导出
  local.js               本机解析 + 客户端分片校验入库（含 part0 锁 / toc-only / MD 通道）
  bus.js                 软总线调度、兜底、看门狗、模式开关、代理名单、外部客户端下发
  treclient.js           调用外部 TRE 解析客户端（POST /parse）与健康检查
  scan.js                目录扫描（含内部目录排除、权限放开、书架联动钩子）
  render.js              ebook://<sha1> 目录/正文渲染 + 整本 MD 导出
server/markdown.js       Markdown 分章（local.js 依赖）
server/txtrule.js        TXT 智能分章（local.js 依赖）
client/
  tre_client.py          独立解析客户端（HTTP 服务）：POST /parse、GET /health、GET /status
  test_client.py         客户端端到端测试（假服务端 + 真解析 + 回传）
proxy/
  tre_proxy.py           NAS/服务器侧代理：轮询领任务、解析、分片回传（可独立跑）
android/reference/
  FnReaderEbook.kt       安卓端 EPUB/MOBI/PDF/TXT/MD 解析、分片构造、toc-only 与单章回传（参考实现）
  FnReaderPdf.kt         安卓端 PDF 文本层解析（依赖 pdfbox-android）
tests/
  md-channel.js          MD 通道自测：分章回传 / 整本回传 / 老通道兼容 / part0 锁
  dispatch.js            调度自测：代理名单 / PDF 阈值 / 无设备兜底
  treclient.js           外部客户端下发、健康检查、失败回落
docs/
  AI-INTEGRATION.md      给另一个 AI 的完整接入说明（主文档）
```

## 快速判断要不要用

- 服务端要把本地电子书变成可读的 `ebook://` 书，并且希望把 EPUB/MOBI 解析卸载到手机：用本引擎。
- 只需要纯解析库、不要软总线：可以只取 `epub.js` / `mobi.js` / `pdf.js` / `text.js` / `markdown.js` /
  `txtrule.js` 和 `local.js`。
- 安卓端已经有自己的解析器：可以只接服务端 + 协议，客户端按 `AI-INTEGRATION.md` 的 JSON 契约实现。

## MD 通道（客户端统一输出）

服务端下发的 `ebook-parse` payload 里带 `output: "md"`，客户端按 Markdown 回传，服务端只负责切章和渲染：

```jsonc
// part0：目录照旧，服务端据此先建目录
{ "schema": "fnreader.ebook.v1", "sha1": "...", "format": "pdf",
  "meta": { "title": "书名" }, "toc": [{ "title": "第一章", "level": 1 }],
  "output": "md", "stats": { "chapters": 12, "parts": 3 } }

// partN：正文改成 MD 字符串
{ "schema": "fnreader.ebook.v1", "sha1": "...", "seq": 1, "total": 3,
  "chapters": [{ "index": 0, "md": "正文第一段。\n\n### 小标题\n\n> 引用一句" }] }

// 或者小书整本一次（服务端自己按 # / ## 切章）
{ "schema": "fnreader.ebook.v1", "sha1": "...", "md": "# 书名\n\n## 第一章\n\n正文..." }
```

两条约定必须守住：单章 MD 里不要用 `#` / `##` 作标题（服务端会当成章名再切一次），用 `###` 及以下；图片用 `![说明]()` 占位，v1 不落图片二进制。

服务端 `mdbook.js` 把 MD 转成段落块（`p / h1~h6 / quote / hr / img / pre`），写盘结构不变，`ebook://<sha1>` 照旧渲染；老客户端的 `chapters[].paragraphs` 通道同时可用，不做迁移也跑得动。

安卓端 PDF 需要两处东西：

```gradle
implementation("com.tom-roush:pdfbox-android:2.0.27.0")
```

```kotlin
// Application.onCreate，中文 CID 的 CMap 靠这一步
PDFBoxResourceLoader.init(applicationContext)
```

## 客户端模块（解析与服务端解绑）

服务端不再自己解析原文件，只保留调度与存储；解析跑在独立进程 `client/tre_client.py`，两条接口：

```jsonc
// 服务端 → 客户端
POST /parse
{ "sha1": "...", "name": "书名", "format": "epub", "size": 1048576,
  "fileUrl": "/api/m/ebook/file/<sha1>", "token": "<apiToken>",
  "serviceBase": "http://<服务端>:1123", "output": "md" }

// 客户端 → 服务端（与手机客户端同一套回传接口）
POST /api/m/ebook/part?sha1=&seq=&total=
{ "schema": "fnreader.ebook.v1", "sha1": "...", "seq": 0, "total": 1,
  "chapters": [{ "index": 0, "md": "整章 Markdown" }] }
```

客户端另有 `GET /health`（返回版本与支持格式）和 `GET /status?sha1=`（单本状态），服务端不用轮询也能观测。

启动客户端：

```bash
python client/tre_client.py --service http://10.5.4.70:1123 --token <apiToken> --port 7801
```

服务端配置（`DEFAULT_CONFIG`）：

```js
treClientUrl: '',              // 非空即启用解绑模式，如 http://10.5.4.70:7801
treClientToken: '',            // 留空沿用 apiToken
serviceBase: '',               // 客户端回传用的服务端地址，必须客户端可达
treClientTimeoutMs: 15000,     // 只等接单确认，不等解析完成
treClientStaleMin: 15,         // 接单后多久没有分片算卡死
treClientFallback: true,       // 客户端不可达/卡死时回落本机解析
```

`bus.js` 在 `treClientUrl` 非空时优先下发；客户端挂掉或超时未回传就回落本机，`treClientFallback: false` 则直接标失败。`ebookMode: 'local'` 时仍然全部本机解析，不受影响。

**用 FnParse-Win64 顶替 Python 客户端**：FnParse 1.1.8 起自带同一套解析端（Kotlin，免 Python），
`treClientUrl` 填 `http://<FnParse 机器 IP>:8790` 即可，`GET /api/win/tre/health` 可查支持格式与版本，
详见 `docs/AI-INTEGRATION.md` §3.10。

## 接入

先读 [`docs/AI-INTEGRATION.md`](docs/AI-INTEGRATION.md)。它按“服务端 → 协议 → 安卓端 → 验收”的顺序写了
文件落点、函数签名、接口、状态机、坑位和验收命令。

## 已验证环境

| 项 | 值 |
| --- | --- |
| 代码基线 | FnReader 3.0.0（`78231d1`）/ yuedu-pro、yuedu-android4 2.6.30.x |
| 端到端验证（历史） | FnReader 2.0.7 debug（端口 1123，NAS `/vol4`）+ yuedu-pro 2.0.6，MuMu Android 12L |
| 结果（历史） | EPUB/MOBI `source=device`；暂停设备后 `source=server`；新书扫描自动派发；`/api/toc`、`/api/content` 返回 `via=ebook-json` |

## 来源

从以下仓库的工作区提取，保留原始模块划分与协议版本：

- FnReader：`legado-web/app/server/src/ebook/*`、`src/markdown.js`、`src/txtrule.js`、`src/server.js`、
  `src/remote.js`、`src/store.js`
- yuedu-pro：`app/src/main/java/io/legado/app/model/FnReaderEbook.kt` 及桥接服务调用点

## 与上游的同步方式

```bash
# 以 FnReader 主线为准，逐文件取上游版本（不要手改，避免再漂移）
git -C <FnReader> show origin/main:legado-web/app/server/src/ebook/bus.js > server/ebook/bus.js
# local.js / pdf.js / scan.js / pdfpages.js 同理
git -C <FnReader> show origin/main:legado-web/app/server/src/markdown.js > server/markdown.js
git -C <FnReader> show origin/main:legado-web/app/server/src/txtrule.js > server/txtrule.js
```

对齐后跑 `node --check` 逐个语法校验；`epub.js` / `mobi.js` / `html.js` 需要 `cheerio` 才能实际加载。
